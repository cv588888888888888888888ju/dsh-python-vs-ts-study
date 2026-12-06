"""Unified preprocessing pipeline for Python and Bash autofix."""

from __future__ import annotations

import time
from typing import Iterable

from .auto_import import auto_import_python
from .bash_string_guard import guard_python_bash_strings
from .gate import RepairResult, verify_python_repair
from .heredoc_guard import guard_bash_heredoc
from .syntax_repair import repair_python_syntax


def preprocess_python(
    code: str,
    *,
    external_bindings: Iterable[str] | None = None,
    async_namespaces: Iterable[str] = ("tools",),
) -> RepairResult:
    """Run syntax_repair -> auto_import under DualGate protection."""
    t0 = time.perf_counter()
    notes: list[str] = []
    current = code

    syn = repair_python_syntax(current, async_namespaces=async_namespaces)
    if syn.applied:
        current = syn.code
        notes.extend(syn.notes)

    imp = auto_import_python(current, external_bindings=external_bindings)
    if imp.applied:
        current = imp.code
        notes.extend(imp.notes)

    if syn.applied or imp.applied:
        verdict = verify_python_repair(code, current, max_changed_lines=6)
        if not verdict.allowed:
            return RepairResult(
                applied=False,
                code=code,
                rejected_reason=verdict.reason,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

    bsg = guard_python_bash_strings(current)
    if bsg.applied:
        current = bsg.code
        notes.extend(bsg.notes)

    if not notes:
        return RepairResult(
            applied=False,
            code=code,
            rejected_reason=syn.rejected_reason or imp.rejected_reason or bsg.rejected_reason,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    return RepairResult(
        applied=True,
        code=current,
        notes=notes,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
    )


def preprocess_bash(cmd: str) -> RepairResult:
    """Run heredoc_guard on a Bash command."""
    return guard_bash_heredoc(cmd)
