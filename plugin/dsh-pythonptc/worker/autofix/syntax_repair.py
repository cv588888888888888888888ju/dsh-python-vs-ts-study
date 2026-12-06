"""Gate-protected deterministic Python syntax micro-repair."""

from __future__ import annotations

import ast
import re
import time
from typing import Iterable

from .gate import RepairResult, parse_python_flexible, verify_python_repair

_COMPOUND_HEAD_RE = re.compile(
    r"^(\s*(?:async\s+def|def|if|elif|else|for|async\s+for|while|try|except|finally|with|async\s+with|class)\b[^#\n]*?)(\s*(?:#.*)?)$"
)
_JS_DECL_RE = re.compile(r"^(\s*)(?:const|let|var)\s+([A-Za-z_][A-Za-z0-9_]*\s*=.*)$")


def _try_unmatched_bracket(lines: list[str], exc: SyntaxError) -> tuple[list[str], str] | None:
    """Repair unmatched closing bracket, including trailing ',\\n)' tuple trap."""
    msg = (exc.msg or "").lower()
    if "unmatched" not in msg or exc.lineno is None:
        return None
    idx = exc.lineno - 1
    if not (0 <= idx < len(lines)):
        return None

    line = lines[idx]
    stripped = line.strip()

    # Real-world pattern: previous line ends with '),' and current line is isolated ')'
    if stripped == ")" and idx > 0:
        prev = lines[idx - 1].rstrip("\r\n")
        prev_code, *prev_comment = prev.split("#", 1)
        if prev_code.rstrip().endswith("),"):
            new_prev = re.sub(r"\),\s*$", ")", prev_code)
            if prev_comment:
                new_prev += "  #" + prev_comment[0]
            new_lines = lines[: idx - 1] + [new_prev + ("\n" if lines[idx - 1].endswith("\n") else "")] + lines[idx + 1 :]
            return new_lines, "[VeriCC:syntax-repair] removed trailing ',\\n)'"

    # General isolated unmatched closing bracket on error line
    if stripped in {")", "]", "}"}:
        new_lines = lines[:idx] + lines[idx + 1 :]
        return new_lines, f"[VeriCC:syntax-repair] removed unmatched '{stripped}'"

    if exc.offset is not None and 1 <= exc.offset <= len(line):
        pos = exc.offset - 1
        if line[pos] in {")", "]", "}"}:
            new_line = line[:pos] + line[pos + 1 :]
            new_lines = lines[:idx] + [new_line] + lines[idx + 1 :]
            return new_lines, f"[VeriCC:syntax-repair] removed unmatched '{line[pos]}'"

    return None


def _try_missing_colon(lines: list[str], exc: SyntaxError) -> tuple[list[str], str] | None:
    """Repair missing ':' at the end of a compound statement header."""
    if exc.lineno is None:
        return None
    idx = exc.lineno - 1
    if not (0 <= idx < len(lines)):
        return None

    raw = lines[idx].rstrip("\r\n")
    m = _COMPOUND_HEAD_RE.match(raw)
    if not m:
        return None
    head, tail = m.group(1).rstrip(), m.group(2)
    if head.endswith(":"):
        return None

    ending = "\n" if lines[idx].endswith("\n") else ""
    new_line = f"{head}:{tail}{ending}"
    new_lines = lines[:idx] + [new_line] + lines[idx + 1 :]
    return new_lines, "[VeriCC:syntax-repair] added missing ':'"


def _try_js_decl(lines: list[str], exc: SyntaxError) -> tuple[list[str], str] | None:
    """Repair top-level/line-start JS 'const'/'let'/'var' declaration typo."""
    if exc.lineno is None:
        return None
    idx = exc.lineno - 1
    if not (0 <= idx < len(lines)):
        return None

    raw = lines[idx].rstrip("\r\n")
    m = _JS_DECL_RE.match(raw)
    if not m:
        return None
    ending = "\n" if lines[idx].endswith("\n") else ""
    new_line = f"{m.group(1)}{m.group(2)}{ending}"
    new_lines = lines[:idx] + [new_line] + lines[idx + 1 :]
    return new_lines, "[VeriCC:syntax-repair] stripped JS declaration keyword"


def _insert_missing_awaits(code: str, async_namespaces: frozenset[str]) -> tuple[str, list[str]]:
    """Insert 'await ' before bare calls to known async namespaces."""
    wrapped = False
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        msg = str(exc.msg or "").lower()
        if "outside" in msg and ("await" in msg or "return" in msg):
            wrapped_code = "async def __dsh_main__():\n" + "\n".join(
                ("    " + ln if ln else "") for ln in code.splitlines()
            )
            tree = ast.parse(wrapped_code)
            wrapped = True
        else:
            return code, []

    parent_map: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parent_map[id(child)] = parent

    targets: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Attribute):
            continue
        if not isinstance(node.func.value, ast.Name):
            continue
        if node.func.value.id not in async_namespaces:
            continue
        parent = parent_map.get(id(node))
        if isinstance(parent, ast.Await):
            continue
        lineno = node.lineno - (1 if wrapped else 0)
        col = node.col_offset - (4 if wrapped else 0)
        if lineno >= 1 and col >= 0:
            targets.append((lineno, col))

    if not targets:
        return code, []

    lines = code.splitlines(keepends=True)
    # Apply in reverse order so earlier offsets stay valid
    for lineno, col in sorted(set(targets), reverse=True):
        idx = lineno - 1
        if 0 <= idx < len(lines):
            ln = lines[idx]
            lines[idx] = ln[:col] + "await " + ln[col:]

    return "".join(lines), [f"[VeriCC:syntax-repair] added 'await' ({len(targets)}x)"]


def repair_python_syntax(
    code: str,
    async_namespaces: Iterable[str] = ("tools",),
) -> RepairResult:
    """Attempt gate-protected deterministic Python syntax micro-repairs."""
    t0 = time.perf_counter()
    notes: list[str] = []
    current = code

    for _ in range(3):
        try:
            parse_python_flexible(current)
            break
        except SyntaxError as exc:
            lines = current.splitlines(keepends=True)
            repaired: tuple[list[str], str] | None = None
            for fixer in (_try_unmatched_bracket, _try_missing_colon, _try_js_decl):
                repaired = fixer(lines, exc)
                if repaired is not None:
                    current = "".join(repaired[0])
                    notes.append(repaired[1])
                    break

            if repaired is None:
                return RepairResult(
                    applied=False,
                    code=code,
                    rejected_reason=f"unrepairable_syntax:{exc.msg}",
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                )

    # Check for missing await on known async namespaces
    ns_set = frozenset(async_namespaces)
    if ns_set:
        try:
            awaited_code, await_notes = _insert_missing_awaits(current, ns_set)
            if await_notes:
                verdict = verify_python_repair(code, awaited_code, max_changed_lines=5)
                if verdict.allowed:
                    current = awaited_code
                    notes.extend(await_notes)
        except SyntaxError:
            pass

    if not notes:
        return RepairResult(
            applied=False,
            code=code,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    return RepairResult(
        applied=True,
        code=current,
        notes=notes,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
    )
