"""Core data structures and DualGate zero-tampering verifier."""

from __future__ import annotations

import ast
import difflib
import io
import textwrap
import tokenize
from collections import Counter
from dataclasses import dataclass, field


@dataclass
class RepairResult:
    """Result of a deterministic autofix pass."""

    applied: bool
    code: str
    notes: list[str] = field(default_factory=list)
    rejected_reason: str | None = None
    latency_ms: float = 0.0


@dataclass(frozen=True)
class GateVerdict:
    """Verdict from DualGate verification."""

    allowed: bool
    reason: str = "ok"


def parse_python_flexible(code: str) -> ast.Module:
    """Parse Python code, allowing top-level await/return via async wrapper."""
    try:
        return ast.parse(code)
    except SyntaxError as exc:
        msg = str(exc.msg or "").lower()
        if "outside" in msg and ("await" in msg or "return" in msg):
            wrapped = "async def __dsh_main__():\n" + textwrap.indent(code, "    ")
            return ast.parse(wrapped)
        raise


def _extract_literal_multiset(code: str) -> Counter[tuple[str, object]]:
    """Extract multiset of all string, bytes, and numeric literals via tokenize."""
    counts: Counter[tuple[str, object]] = Counter()
    reader = io.StringIO(code).readline
    fstring_tokens = tuple(
        getattr(tokenize, name)
        for name in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END")
        if hasattr(tokenize, name)
    )
    for tok in tokenize.generate_tokens(reader):
        if tok.type == tokenize.STRING:
            val = ast.literal_eval(tok.string)
            counts[(type(val).__name__, val)] += 1
        elif tok.type == tokenize.NUMBER:
            val = ast.literal_eval(tok.string)
            counts[(type(val).__name__, val)] += 1
        elif fstring_tokens and tok.type in fstring_tokens:
            counts[(f"fstr_{tok.type}", tok.string)] += 1
    return counts


def _count_changed_lines(before: str, after: str) -> int:
    """Count changed/added/deleted lines, ignoring pure added import lines."""
    b_lines = before.splitlines()
    a_lines = after.splitlines()
    sm = difflib.SequenceMatcher(None, b_lines, a_lines)
    changed = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert":
            non_import = [
                ln for ln in a_lines[j1:j2]
                if ln.strip() and not ln.lstrip().startswith(("import ", "from "))
            ]
            changed += len(non_import)
        elif tag == "delete":
            changed += i2 - i1
        elif tag == "replace":
            changed += max(i2 - i1, j2 - j1)
    return changed


def verify_python_repair(
    before: str,
    after: str,
    max_changed_lines: int = 3,
) -> GateVerdict:
    """Verify that a Python repair is AST-valid, bounded, and literal-preserving."""
    if before == after:
        return GateVerdict(allowed=True, reason="unchanged")

    try:
        parse_python_flexible(after)
    except SyntaxError as exc:
        return GateVerdict(allowed=False, reason=f"after_syntax_error:{exc.msg}")

    if _count_changed_lines(before, after) > max_changed_lines:
        return GateVerdict(allowed=False, reason="max_changed_lines_exceeded")

    try:
        before_lits = _extract_literal_multiset(before)
    except (tokenize.TokenError, SyntaxError, ValueError):
        return GateVerdict(allowed=False, reason="before_tokenize_error")

    try:
        after_lits = _extract_literal_multiset(after)
    except (tokenize.TokenError, SyntaxError, ValueError):
        return GateVerdict(allowed=False, reason="after_tokenize_error")

    if before_lits != after_lits:
        return GateVerdict(allowed=False, reason="literal_multiset_mismatch")

    return GateVerdict(allowed=True, reason="ok")
