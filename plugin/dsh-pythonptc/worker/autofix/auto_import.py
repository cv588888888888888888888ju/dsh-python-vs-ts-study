"""AST-based deterministic auto-import for unambiguous stdlib symbols."""

from __future__ import annotations

import ast
import builtins
import time
from typing import Iterable

from .gate import RepairResult, parse_python_flexible, verify_python_repair

STDLIB_MODULES: frozenset[str] = frozenset({
    "ast",
    "asyncio",
    "base64",
    "collections",
    "copy",
    "csv",
    "dataclasses",
    "datetime",
    "difflib",
    "fnmatch",
    "functools",
    "glob",
    "hashlib",
    "inspect",
    "io",
    "itertools",
    "json",
    "math",
    "os",
    "pathlib",
    "pprint",
    "re",
    "shutil",
    "statistics",
    "subprocess",
    "sys",
    "tempfile",
    "textwrap",
    "time",
    "tokenize",
    "traceback",
    "typing",
    "urllib",
    "uuid",
})

STDLIB_SYMBOLS: dict[str, str] = {
    "Path": "from pathlib import Path",
    "Counter": "from collections import Counter",
    "defaultdict": "from collections import defaultdict",
    "dataclass": "from dataclasses import dataclass",
}

DEFAULT_EXTERNAL_BINDINGS: frozenset[str] = frozenset({"tools", "vericc_hole"})
BUILTIN_NAMES: frozenset[str] = frozenset(dir(builtins))


def _collect_defined_names(tree: ast.AST) -> set[str]:
    """Collect all locally bound, imported, or parameter names in the AST."""
    defined: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            defined.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name != "__dsh_main__":
                defined.add(node.name)
        elif isinstance(node, ast.arg):
            defined.add(node.arg)
        elif isinstance(node, ast.alias):
            bound = node.asname if node.asname else node.name.split(".")[0]
            defined.add(bound)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            defined.update(node.names)
    return defined


def _collect_loaded_names(tree: ast.AST) -> list[str]:
    """Collect loaded variable names in source order (deduplicated)."""
    seen: set[str] = set()
    ordered: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in seen:
                seen.add(node.id)
                ordered.append(node.id)
    return ordered


def _insert_imports(code: str, import_lines: list[str]) -> str:
    """Insert import statements at top of module, after docstring/__future__."""
    lines = code.splitlines(keepends=True)
    insert_idx = 0
    try:
        mod = ast.parse(code)
        for stmt in mod.body:
            if (
                isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
                and stmt.lineno == 1
            ):
                insert_idx = stmt.end_lineno or 1
            elif isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
                insert_idx = max(insert_idx, stmt.end_lineno or insert_idx)
            else:
                break
    except SyntaxError:
        pass

    block = "".join(f"{line}\n" for line in import_lines)
    if insert_idx == 0:
        return block + code
    prefix = "".join(lines[:insert_idx])
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    suffix = "".join(lines[insert_idx:])
    return prefix + block + suffix


def auto_import_python(
    code: str,
    external_bindings: Iterable[str] | None = None,
) -> RepairResult:
    """Insert unambiguous stdlib imports for undefined free variables."""
    t0 = time.perf_counter()
    try:
        tree = parse_python_flexible(code)
    except SyntaxError:
        return RepairResult(
            applied=False,
            code=code,
            rejected_reason="syntax_error",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    ext = set(DEFAULT_EXTERNAL_BINDINGS)
    if external_bindings is not None:
        ext.update(external_bindings)

    defined = _collect_defined_names(tree)
    loaded = _collect_loaded_names(tree)

    imports_to_add: list[str] = []
    for name in loaded:
        if name in defined or name in BUILTIN_NAMES or name in ext:
            continue
        if name in STDLIB_MODULES:
            imports_to_add.append(f"import {name}")
        elif name in STDLIB_SYMBOLS:
            imports_to_add.append(STDLIB_SYMBOLS[name])

    if not imports_to_add:
        return RepairResult(
            applied=False,
            code=code,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    new_code = _insert_imports(code, imports_to_add)
    verdict = verify_python_repair(code, new_code)
    if not verdict.allowed:
        return RepairResult(
            applied=False,
            code=code,
            rejected_reason=verdict.reason,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    return RepairResult(
        applied=True,
        code=new_code,
        notes=[f"[VeriCC:auto-import] {stmt}" for stmt in imports_to_add],
        latency_ms=(time.perf_counter() - t0) * 1000.0,
    )
