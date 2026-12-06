"""Indented heredoc auto-dedent and Bash pre-flight guard."""

from __future__ import annotations

import os
import re
import subprocess
import textwrap
import time

from .gate import RepairResult

_HEREDOC_START_RE = re.compile(
    r"<<(-?)\s*(?:'([A-Za-z_][A-Za-z0-9_]*)'|\"([A-Za-z_][A-Za-z0-9_]*)\"|\\([A-Za-z_][A-Za-z0-9_]*)|([A-Za-z_][A-Za-z0-9_]*))"
)


def _extract_delimiter(line: str) -> str | None:
    """Extract heredoc delimiter identifier from a bash line if present."""
    m = _HEREDOC_START_RE.search(line)
    if not m:
        return None
    for grp in m.groups()[1:]:
        if grp is not None:
            return grp
    return None


def _nonempty_lines_preserved(before: str, after: str) -> bool:
    """Verify all non-empty lines retain order and non-whitespace content."""
    b_nonempty = [ln.strip() for ln in before.splitlines() if ln.strip()]
    a_nonempty = [ln.strip() for ln in after.splitlines() if ln.strip()]
    return b_nonempty == a_nonempty


def guard_bash_heredoc(cmd: str) -> RepairResult:
    """Normalize indented bash heredocs to column 0 or emit diagnostic warnings."""
    t0 = time.perf_counter()
    lines = cmd.splitlines(keepends=True)

    i = 0
    modified = False
    notes: list[str] = []

    while i < len(lines):
        delim = _extract_delimiter(lines[i])
        if delim is None:
            i += 1
            continue

        # Search for closing delimiter after line i
        exact_idx: int | None = None
        indented_idx: int | None = None
        inline_split_idx: int | None = None
        inline_re = re.compile(
            rf"^([ \t]*){re.escape(delim)}\s*(;|&&|\|\|)\s*(.+)$"
        )
        for j in range(i + 1, len(lines)):
            raw = lines[j].rstrip("\r\n")
            if raw == delim:
                exact_idx = j
                break
            if raw.rstrip(" \t") == delim:
                eol = lines[j][len(raw) :] or "\n"
                lines[j] = f"{delim}{eol}"
                modified = True
                notes.append("[VeriCC:heredoc-trailing-ws]")
                exact_idx = j
                break
            if raw.strip(" \t") == delim and indented_idx is None:
                indented_idx = j
            if inline_split_idx is None:
                m_inline = inline_re.match(raw)
                if m_inline:
                    inline_split_idx = j

        if exact_idx is not None:
            i = exact_idx + 1
            continue

        if inline_split_idx is not None and indented_idx is None:
            raw = lines[inline_split_idx].rstrip("\r\n")
            eol = lines[inline_split_idx][len(raw) :] or "\n"
            m_inline = inline_re.match(raw)
            assert m_inline is not None
            lead_ws, op, rest_cmd = m_inline.group(1), m_inline.group(2), m_inline.group(3)
            # Split into closing delimiter line + trailing command line
            # Note: if op is ';', it can be dropped or kept; 'delim\nrest_cmd' is cleanest
            trailing = rest_cmd if op == ";" else f"{op} {rest_cmd}"
            lines = (
                lines[:inline_split_idx]
                + [f"{lead_ws}{delim}\n", f"{trailing}{eol}"]
                + lines[inline_split_idx + 1 :]
            )
            modified = True
            notes.append("[VeriCC:heredoc-inline-split]")
            if not lead_ws:
                i = inline_split_idx + 1
                continue
            indented_idx = inline_split_idx

        if indented_idx is None:
            return RepairResult(
                applied=False,
                code=cmd,
                notes=[f"[VeriCC:heredoc-warn] unclosed heredoc delimiter '{delim}'"],
                rejected_reason=f"unclosed_heredoc:{delim}",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Try full textwrap.dedent first
        dedented = textwrap.dedent(cmd)
        d_lines = dedented.splitlines(keepends=True)
        if (
            indented_idx < len(d_lines)
            and d_lines[indented_idx].rstrip("\r\n") == delim
            and _nonempty_lines_preserved(cmd, dedented)
        ):
            return RepairResult(
                applied=True,
                code=dedented,
                notes=["[VeriCC:heredoc-dedent]"],
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Otherwise dedent only the heredoc block (i+1 .. indented_idx)
        closing_raw = lines[indented_idx].rstrip("\r\n")
        indent_len = len(closing_raw) - len(closing_raw.lstrip(" \t"))
        indent_prefix = closing_raw[:indent_len]

        new_block: list[str] = []
        for k in range(i + 1, indented_idx + 1):
            ln = lines[k]
            if ln.startswith(indent_prefix):
                new_block.append(ln[indent_len:])
            elif ln.strip() == "":
                new_block.append(ln)
            else:
                # Strip up to indent_len leading spaces/tabs safely
                stripped = ln.lstrip(" \t")
                lead = len(ln) - len(stripped)
                cut = min(lead, indent_len)
                new_block.append(ln[cut:])

        lines = lines[: i + 1] + new_block + lines[indented_idx + 1 :]
        modified = True
        notes.append("[VeriCC:heredoc-dedent]")
        i = indented_idx + 1

    if not modified:
        result_code = cmd
    else:
        result_code = "".join(lines)
        if "[VeriCC:heredoc-inline-split]" not in notes and not _nonempty_lines_preserved(
            cmd, result_code
        ):
            return RepairResult(
                applied=False,
                code=cmd,
                rejected_reason="heredoc_content_mismatch",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

    # Post-heredoc runtime guards: only run if bash -n fails
    if not _bash_syntax_ok(result_code):
        restored = _restore_control_chars(result_code)
        if restored is not None and _bash_syntax_ok(restored):
            result_code = restored
            modified = True
            notes.append("[VeriCC:bash-ctrl-restore]")

    if not _bash_syntax_ok(result_code):
        promoted = _promote_inline_script_heredoc(result_code)
        if promoted is not None:
            result_code = promoted
            modified = True
            notes.append("[VeriCC:heredoc-promote]")

    if not modified:
        return RepairResult(
            applied=False,
            code=cmd,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    return RepairResult(
        applied=True,
        code=result_code,
        notes=notes,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
    )


def _bash_syntax_ok(cmd: str) -> bool:
    """Check bash syntax with LC_ALL=C bash -n -c."""
    try:
        proc = subprocess.run(
            ["bash", "-n", "-c", cmd],
            env={**os.environ, "LC_ALL": "C"},
            capture_output=True,
            text=True,
            timeout=2,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _restore_control_chars(cmd: str) -> str | None:
    """Restore raw control characters eaten by non-raw Python strings."""
    ctrl_map = {"\x08": "\\b", "\x07": "\\a", "\x0c": "\\f", "\x0b": "\\v"}
    if not any(ch in cmd for ch in ctrl_map):
        return None
    out = cmd
    for ch, rep in ctrl_map.items():
        out = out.replace(ch, rep)
    return out if out != cmd else None


_INLINE_SCRIPT_RE = re.compile(
    r"\b(python3|node)\s+(-[ce])\s+'((?:\\'|[^'])*)'",
    re.DOTALL,
)
_DANGEROUS_VERBS = ("rm ", "dd ", "mkfs", "chmod ", "chown ", "curl ", "wget ", "kill ")
_NUM_RE = re.compile(r"\b\d{2,}\b")
_PATH_RE = re.compile(r"/[A-Za-z0-9_.\-/]+")


def _conserves_safety(before: str, after: str) -> bool:
    """Ensure no new dangerous verbs, paths, or multi-digit numbers were introduced."""
    for verb in _DANGEROUS_VERBS:
        if verb in after and verb not in before:
            return False
    if set(_NUM_RE.findall(after)) - set(_NUM_RE.findall(before)):
        return False
    if set(_PATH_RE.findall(after)) - set(_PATH_RE.findall(before)):
        return False
    return True


def _promote_inline_script_heredoc(cmd: str) -> str | None:
    """Promote colliding python3 -c '...' / node -e '...' to single-quoted heredoc."""
    m = _INLINE_SCRIPT_RE.search(cmd)
    if not m:
        return None
    interp, flag, body = m.group(1), m.group(2), m.group(3)
    if (interp == "python3" and flag != "-c") or (interp == "node" and flag != "-e"):
        return None

    decoded = body.replace("\\'", "'")
    if "\n" not in decoded and "\\n" in decoded:
        decoded = decoded.replace("\\n", "\n")

    if interp == "python3":
        try:
            compile(decoded, "<heredoc>", "exec")
        except SyntaxError:
            return None
        tag = "__VERICC_PYEOF__"
    else:
        tag = "__VERICC_JSEOF__"

    if tag in decoded:
        return None

    replacement = f"{interp} - <<'{tag}'\n{decoded.rstrip(chr(10))}\n{tag}"
    candidate = cmd[: m.start()] + replacement + cmd[m.end() :]

    if not _conserves_safety(cmd, candidate):
        return None
    if not _bash_syntax_ok(candidate):
        return None
    return candidate
