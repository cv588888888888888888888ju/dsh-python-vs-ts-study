"""Python AST guard for inline Bash strings passed to tools.bash."""

from __future__ import annotations

import ast
import re
import time

from .gate import RepairResult, verify_python_repair

_REGEX_BS_RE = re.compile(r"\\([dswb.()|\[\]])")
_UNICODE_HEX_RE = re.compile(r"\\([xuN])")


def _build_line_offsets(src: str) -> list[int]:
    offsets = [0]
    for line in src.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def _offset(offsets: list[int], lineno: int, col: int) -> int:
    return offsets[lineno - 1] + col


def _is_tools_bash_call(node: ast.Call) -> bool:
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "bash"
        and isinstance(func.value, ast.Name)
        and func.value.id == "tools"
    )


def _extract_command_expr(call: ast.Call) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg == "command":
            return kw.value
    if call.args:
        arg0 = call.args[0]
        if isinstance(arg0, ast.Dict):
            for k, v in zip(arg0.keys, arg0.values):
                if isinstance(k, ast.Constant) and k.value == "command":
                    return v
        elif isinstance(arg0, (ast.Constant, ast.Name)):
            return arg0
    return None


def _ends_with_odd_backslashes(body: str) -> bool:
    count = 0
    for ch in reversed(body):
        if ch == "\\":
            count += 1
        else:
            break
    return (count % 2) == 1


def _repair_string_slice(raw_slice: str) -> str | None:
    if not raw_slice:
        return None
    # Skip already-raw or f-strings
    prefix_end = 0
    while prefix_end < len(raw_slice) and raw_slice[prefix_end].isalpha():
        prefix_end += 1
    prefix = raw_slice[:prefix_end].lower()
    if "r" in prefix or "f" in prefix or "b" in prefix:
        return None

    quote_part = raw_slice[prefix_end:]
    is_triple = quote_part.startswith('"""') or quote_part.startswith("'''")
    has_sq_escape = "'\\''" in quote_part
    has_regex_bs = bool(_REGEX_BS_RE.search(quote_part))

    if not has_sq_escape and not has_regex_bs:
        return None

    if is_triple:
        q = quote_part[:3]
        body = quote_part[3:-3]
        if _UNICODE_HEX_RE.search(body) or _ends_with_odd_backslashes(body):
            return None
        return f"r{q}{body}{q}"

    # Single-line double-quoted string with Bash '\'' idiom
    if quote_part.startswith('"') and quote_part.endswith('"') and has_sq_escape:
        fixed = quote_part.replace("'\\''", "'\\\\''")
        if fixed != quote_part:
            return fixed

    return None


def guard_python_bash_strings(code: str) -> RepairResult:
    """Protect non-raw Python string literals passed to tools.bash."""
    t0 = time.perf_counter()
    if "tools.bash" not in code or ("'" not in code and "\\" not in code):
        return RepairResult(
            applied=False,
            code=code,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    try:
        tree = ast.parse(code)
    except SyntaxError:
        return RepairResult(
            applied=False,
            code=code,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    # Track latest string Constant assigned to local variables
    var_consts: dict[str, ast.Constant] = {}
    target_nodes: list[ast.Constant] = []
    seen_ids: set[int] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            tgt = node.targets[0]
            if (
                isinstance(tgt, ast.Name)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                var_consts[tgt.id] = node.value
        elif isinstance(node, ast.Call) and _is_tools_bash_call(node):
            expr = _extract_command_expr(node)
            const_node: ast.Constant | None = None
            if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
                const_node = expr
            elif isinstance(expr, ast.Name) and expr.id in var_consts:
                const_node = var_consts[expr.id]
            if (
                const_node is not None
                and id(const_node) not in seen_ids
                and const_node.lineno is not None
                and const_node.end_lineno is not None
                and const_node.end_col_offset is not None
            ):
                seen_ids.add(id(const_node))
                target_nodes.append(const_node)

    if not target_nodes:
        return RepairResult(
            applied=False,
            code=code,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    offsets = _build_line_offsets(code)
    edits: list[tuple[int, int, str]] = []
    for cnode in target_nodes:
        start = _offset(offsets, cnode.lineno, cnode.col_offset)
        end = _offset(offsets, cnode.end_lineno, cnode.end_col_offset)
        raw_slice = code[start:end]
        repaired = _repair_string_slice(raw_slice)
        if repaired is not None and repaired != raw_slice:
            edits.append((start, end, repaired))

    if not edits:
        return RepairResult(
            applied=False,
            code=code,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    edits.sort(key=lambda e: e[0], reverse=True)
    new_code = code
    for start, end, rep in edits:
        new_code = new_code[:start] + rep + new_code[end:]

    try:
        ast.parse(new_code)
    except SyntaxError as exc:
        return RepairResult(
            applied=False,
            code=code,
            rejected_reason=f"syntax_error:{exc}",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    return RepairResult(
        applied=True,
        code=new_code,
        notes=["[VeriCC:bash-string-guard]"],
        latency_ms=(time.perf_counter() - t0) * 1000.0,
    )
