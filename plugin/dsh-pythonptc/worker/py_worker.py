#!/usr/bin/env python3
"""Stateless per-call Python PTC worker with bidirectional NDJSON RPC."""

import asyncio
import json
import os
import sys
import textwrap
import traceback


def _compress_traceback(tb: str, max_chars: int = 1200) -> str:
    """FAIL_COMPRESS: compress long/repetitive tracebacks by >=50% while keeping root cause."""
    if len(tb) <= 400:
        return tb
    lines = tb.splitlines()
    if len(lines) <= 10 and len(tb) <= max_chars:
        return tb

    # Keep header ("Traceback (most recent call last):"), first 2 frames, and last 3 frames + exception line
    head = lines[:5]
    tail = lines[-7:]
    omitted = len(lines) - len(head) - len(tail)
    if omitted > 0:
        compressed = "\n".join(
            head
            + [f"  ... [FAIL_COMPRESS: {omitted} noisy/repeated traceback lines omitted] ..."]
            + tail
        )
        if len(compressed) <= len(tb) * 0.5 or len(compressed) <= max_chars:
            return compressed

    # Fallback: hard-keep first 150 chars + last 350 chars
    if len(tb) > 550:
        return (
            tb[:150]
            + f"\n... [FAIL_COMPRESS: {len(tb) - 500} chars omitted] ...\n"
            + tb[-350:]
        )
    return tb


def _make_virtual_fs_open(workspace_root: str):
    """VirtualFSProxy: block open() outside workspace_root."""
    real_root = os.path.realpath(workspace_root)
    real_open = open

    def _vfs_open(file, *args, **kwargs):
        if isinstance(file, int):
            raise PermissionError(f"VirtualFSProxy blocked raw fd open({file})")
        path_str = os.fspath(file)
        candidate = path_str if os.path.isabs(path_str) else os.path.join(real_root, path_str)
        resolved = os.path.realpath(candidate)
        if os.path.commonpath([real_root, resolved]) != real_root:
            raise PermissionError(
                f"VirtualFSProxy blocked out-of-workspace open(): {path_str!r} (root={real_root!r})"
            )
        return real_open(resolved, *args, **kwargs)

    return _vfs_open


def _write_frame(proto_out, obj: dict) -> None:
    line = json.dumps(obj, allow_nan=False, separators=(",", ":"))
    proto_out.write(line + "\n")
    proto_out.flush()


class _LogWriter:
    def __init__(self, proto_out) -> None:
        self._proto_out = proto_out
        self._buf = ""

    def write(self, s: str) -> int:
        if not s:
            return 0
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            _write_frame(self._proto_out, {"type": "log", "text": line})
        return len(s)

    def flush(self) -> None:
        if self._buf:
            _write_frame(self._proto_out, {"type": "log", "text": self._buf})
            self._buf = ""

    def isatty(self) -> bool:
        return False


class _BindingNamespace:
    def __init__(self, name: str, members: list[str], call_fn) -> None:
        self._name = name
        self._members = set(members)
        self._call_fn = call_fn

    def _get_member(self, member: str):
        if member not in self._members:
            raise AttributeError(f"'{self._name}' has no member '{member}'")

        async def _invoke(*args, **kwargs):
            if args and kwargs:
                raise TypeError(f"{self._name}.{member}() takes either a dict argument or keyword arguments, not both")
            payload = args[0] if args else kwargs
            return await self._call_fn(self._name, member, payload)

        return _invoke

    def __getattr__(self, item: str):
        return self._get_member(item)

    def __getitem__(self, item: str):
        if not isinstance(item, str):
            raise KeyError(item)
        try:
            return self._get_member(item)
        except AttributeError as exc:
            raise KeyError(item) from exc


async def _run_worker() -> None:
    proto_fd = os.dup(1)
    proto_out = os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)
    noise_r_fd, noise_w_fd = os.pipe()
    os.dup2(noise_w_fd, 1)
    os.dup2(noise_w_fd, 2)
    os.close(noise_w_fd)

    init_line = sys.stdin.readline()
    if not init_line:
        return

    try:
        req = json.loads(init_line)
    except Exception as exc:
        _write_frame(proto_out, {"type": "result", "ok": False, "kind": "protocol", "message": f"Invalid init frame: {exc}"})
        return

    if req.get("type") != "run":
        _write_frame(proto_out, {"type": "result", "ok": False, "kind": "protocol", "message": "Expected 'run' frame"})
        return

    cwd = req.get("cwd")
    if cwd:
        os.chdir(cwd)

    log_writer = _LogWriter(proto_out)
    sys.stdout = log_writer
    sys.stderr = log_writer

    loop = asyncio.get_running_loop()
    pending: dict[int, asyncio.Future] = {}
    next_id = 1

    # Start async stdin reader for call_result frames
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)

    async def _read_loop() -> None:
        buf = bytearray()
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    raw = bytes(buf[:nl])
                    del buf[: nl + 1]
                    if not raw:
                        continue
                    try:
                        msg = json.loads(raw.decode("utf-8"))
                    except Exception:
                        continue
                    if msg.get("type") == "call_result":
                        cid = msg.get("id")
                        fut = pending.pop(cid, None)
                        if fut is not None and not fut.done():
                            fut.set_result(msg)
        except BaseException as exc:
            for fut in list(pending.values()):
                if not fut.done():
                    fut.set_exception(exc)
            pending.clear()
        finally:
            for fut in list(pending.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError("Host pipe closed"))
            pending.clear()

    read_task = asyncio.create_task(_read_loop())

    noise_reader = asyncio.StreamReader()
    noise_protocol = asyncio.StreamReaderProtocol(noise_reader)
    noise_r_file = os.fdopen(noise_r_fd, "rb", buffering=0)
    await loop.connect_read_pipe(lambda: noise_protocol, noise_r_file)

    async def _noise_loop() -> None:
        buf = bytearray()
        while True:
            chunk = await noise_reader.read(65536)
            if not chunk:
                if buf:
                    text = bytes(buf).decode("utf-8", errors="replace").rstrip("\r\n")
                    _write_frame(proto_out, {"type": "log", "text": text})
                    buf.clear()
                break
            buf.extend(chunk)
            while True:
                nl = buf.find(b"\n")
                if nl < 0:
                    break
                raw = bytes(buf[:nl])
                del buf[: nl + 1]
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                _write_frame(proto_out, {"type": "log", "text": text})

    noise_task = asyncio.create_task(_noise_loop())

    error_classes: dict[str, tuple[type[Exception], str]] = {}
    exec_globals: dict[str, object] = {"__name__": "__ptc__"}

    import linecache
    import vericc_hook

    vericc_hook.set_cache_dir(req.get("vericcCacheDir"))
    exec_globals["vericc_hole"] = vericc_hook.vericc_hole
    if req.get("virtualFs") or req.get("sandboxPolicy"):
        vfs_root = cwd or os.getcwd()
        exec_globals["open"] = _make_virtual_fs_open(vfs_root)

    fast_bridge = None
    if req.get("fastLayer") or req.get("fastLayerStorePath"):
        from fast_layer_bridge import FastLayerBridge

        fast_bridge = FastLayerBridge(store_path=req.get("fastLayerStorePath"), enabled=True)

    async def _send_host_call(ns: str, member: str, payload):
        nonlocal next_id
        cid = next_id
        next_id += 1
        fut = loop.create_future()
        pending[cid] = fut
        try:
            _write_frame(proto_out, {"type": "call", "id": cid, "namespace": ns, "member": member, "args": payload})
        except (TypeError, ValueError) as exc:
            pending.pop(cid, None)
            raise TypeError(f"Binding call arguments must be lossless JSON: {exc}") from exc
        return await fut

    def _get_pattern_learner():
        try:
            from autofix.pattern_learner import PatternLearner as _PatternLearner
            p_path = (
                req.get("learnedPatternsPath")
                or os.environ.get("VERICC_LEARNED_PATTERNS_PATH")
                or os.path.join(os.path.expanduser("~"), ".dsh", "vericc_learned_patterns.json")
            )
            return _PatternLearner(store_path=p_path)
        except Exception:
            return None

    async def _host_call(ns: str, member: str, payload):
        if member == "bash" and isinstance(payload, dict) and isinstance(payload.get("command"), str):
            try:
                from autofix.pipeline import preprocess_bash as _preprocess_bash
                bash_prep = _preprocess_bash(payload["command"])
                if bash_prep.applied:
                    payload = {**payload, "command": bash_prep.code}
                    note = "; ".join(bash_prep.notes) if bash_prep.notes else "heredoc dedent"
                    log_writer.write(f"[VeriCC:heredoc-dedent] {note}\n")
            except Exception:
                pass
        res = await _send_host_call(ns, member, payload)
        if res.get("ok"):
            return res.get("value")
        err_info = res.get("error") or {}
        err_msg = err_info.get("message", "Binding call failed")

        if fast_bridge is not None:
            rewritten, dec = fast_bridge.match_and_rewrite(ns, member, payload, err_msg)
            if rewritten is not None and dec is not None and dec.allowed:
                res2 = await _send_host_call(ns, member, rewritten)
                if res2.get("ok"):
                    return res2.get("value")
                err_info = res2.get("error") or err_info
                err_msg = err_info.get("message", err_msg)

        if member == "bash" and isinstance(payload, dict) and isinstance(payload.get("command"), str):
            learner = _get_pattern_learner()
            if learner is not None:
                pat_res = learner.apply_pattern("bash", payload["command"], err_msg)
                if pat_res.applied:
                    import subprocess as _subp
                    chk = _subp.run(
                        ["bash", "-n"],
                        input=pat_res.code,
                        text=True,
                        capture_output=True,
                    )
                    if chk.returncode == 0:
                        log_writer.write(f"[VeriCC:learned-pattern] {','.join(pat_res.notes)}\n")
                        res_pat = await _send_host_call(ns, member, {**payload, "command": pat_res.code})
                        if res_pat.get("ok"):
                            return res_pat.get("value")
                        err_info = res_pat.get("error") or err_info
                        err_msg = err_info.get("message", err_msg)
                    for rname in pat_res.notes:
                        if rname.startswith("pattern:"):
                            learner.record_outcome(rname.split(":", 1)[1], False)

        if ns in error_classes:
            err_cls, prop = error_classes[ns]
            err = err_cls(err_msg)
            setattr(err, prop, member)
            raise err
        raise RuntimeError(err_msg)

    for b in req.get("bindings", []):
        gname = b["global"]
        members = b.get("members", [])
        ec = b.get("errorClass")
        if ec:
            ec_name = ec["name"]
            ec_prop = ec["memberNameProperty"]
            ec_cls = type(ec_name, (Exception,), {})
            error_classes[gname] = (ec_cls, ec_prop)
            exec_globals[ec_name] = ec_cls
        exec_globals[gname] = _BindingNamespace(gname, members, _host_call)

    program = req.get("program", "")
    binding_globals = [b["global"] for b in req.get("bindings", []) if isinstance(b, dict) and b.get("global")]
    if program.strip():
        try:
            from autofix.pipeline import preprocess_python as _preprocess_python
            py_prep = _preprocess_python(
                program,
                external_bindings=list(exec_globals.keys()),
                async_namespaces=() if "asyncio.gather" in program else binding_globals,
            )
            if py_prep.applied:
                program = py_prep.code
                note = "; ".join(py_prep.notes) if py_prep.notes else "autofix applied"
                log_writer.write(f"[VeriCC:autofix] {note}\n")
        except Exception:
            pass
    body = textwrap.indent(program, "    ") if program.strip() else "    pass"
    wrapped = f"async def __dsh_main__():\n{body}\n"

    try:
        linecache.cache["<ptc>"] = (len(wrapped), None, wrapped.splitlines(True), "<ptc>")
        try:
            code_obj = compile(wrapped, "<ptc>", "exec")
            learned_pids: list[str] = []
        except SyntaxError as syn_exc:
            learner = _get_pattern_learner()
            pat_res = learner.apply_pattern("python", program, f"SyntaxError: {syn_exc}") if learner else None
            if pat_res is None or not pat_res.applied:
                raise
            learned_pids = [
                r.split(":", 1)[1] for r in pat_res.notes if r.startswith("pattern:")
            ]
            body2 = textwrap.indent(pat_res.code, "    ") if pat_res.code.strip() else "    pass"
            wrapped2 = f"async def __dsh_main__():\n{body2}\n"
            linecache.cache["<ptc>"] = (len(wrapped2), None, wrapped2.splitlines(True), "<ptc>")
            try:
                code_obj = compile(wrapped2, "<ptc>", "exec")
            except SyntaxError:
                for pid in learned_pids:
                    learner.record_outcome(pid, False)
                raise
            log_writer.write(f"[VeriCC:learned-pattern] {','.join(pat_res.notes)}\n")
        try:
            exec(code_obj, exec_globals)
            val = await exec_globals["__dsh_main__"]()
        except BaseException:
            if learned_pids and learner is not None:
                for pid in learned_pids:
                    learner.record_outcome(pid, False)
            raise
    except BaseException as exc:
        log_writer.flush()
        tb = _compress_traceback(traceback.format_exc())
        if isinstance(exc, (AttributeError, TypeError, KeyError, NameError)):
            try:
                from autofix.diag_complete import build_diagnostic_card as _build_diagnostic_card
                card = _build_diagnostic_card(exc, scope_names=list(exec_globals.keys()))
                if card:
                    tb = f"{tb}\n{card[:399]}"
            except Exception:
                pass
        _write_frame(proto_out, {"type": "result", "ok": False, "kind": "exception", "message": tb})
        read_task.cancel()
        noise_task.cancel()
        return

    log_writer.flush()
    try:
        frame = json.dumps({"type": "result", "ok": True, "value": val}, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        _write_frame(
            proto_out,
            {"type": "result", "ok": False, "kind": "invalid-output", "message": f"Completion value is not lossless JSON: {exc}"},
        )
        read_task.cancel()
        noise_task.cancel()
        return

    proto_out.write(frame + "\n")
    proto_out.flush()
    read_task.cancel()
    noise_task.cancel()


if __name__ == "__main__":
    asyncio.run(_run_worker())
