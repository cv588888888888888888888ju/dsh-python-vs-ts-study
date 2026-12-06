#!/usr/bin/env python3
"""Read-only empirical analyzer for DSH session.v4.jsonl.zstd run_code calls.

Compares Python vs TypeScript tool-use error rates across DSH sessions,
computes Wilson 95% confidence intervals, two-sample Z-tests, exact two-sided
p-values, and emits anonymized error signatures.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

try:
    from compression import zstd as _zstd
except ImportError:
    _zstd = None


def decompress_zstd(path: Path) -> str:
    """Decompress a .zstd file using stdlib compression.zstd or zstd CLI."""
    if _zstd is not None:
        return _zstd.decompress(path.read_bytes()).decode("utf-8", errors="replace")
    proc = subprocess.run(
        ["zstd", "-dc", str(path)],
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace")


def wilson_ci(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Return (low, high) Wilson score 95% confidence interval for proportion k/n."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def two_sample_z_test(k1: int, n1: int, k2: int, n2: int) -> dict[str, float]:
    """Compute two-sample proportion Z-statistic, two-sided p-value, and RR."""
    if n1 == 0 or n2 == 0:
        return {"z": 0.0, "p_value": 1.0, "relative_risk": 1.0}
    p1 = k1 / n1
    p2 = k2 / n2
    p_pool = (k1 + k2) / (n1 + n2)
    se = math.sqrt(p_pool * (1.0 - p_pool) * (1.0 / n1 + 1.0 / n2))
    z = (p1 - p2) / se if se > 0 else 0.0
    p_val = math.erfc(abs(z) / math.sqrt(2.0))
    rr = (p1 / p2) if p2 > 0 else float("inf")
    return {"z": round(z, 4), "p_value": round(p_val, 6), "relative_risk": round(rr, 4)}


def anonymize_signature(text: str) -> str:
    """Strip paths, quoted strings, and identifiers from an error line."""
    line = text.strip().splitlines()[0] if text.strip() else ""
    line = re.sub(r"(/[A-Za-z0-9._~-]+)+", "<PATH>", line)
    line = re.sub(r"[A-Za-z]:\\\\[^\s'\"]+", "<PATH>", line)
    line = re.sub(r"'[^']*'", "'<STR>'", line)
    line = re.sub(r'"[^"]*"', '"<STR>"', line)
    line = re.sub(r"`[^`]*`", "`<STR>`", line)
    line = re.sub(r"\bline \d+\b", "line <N>", line)
    line = re.sub(r":\d+(:\d+)?", ":<N>", line)
    line = re.sub(r"\b[0-9a-f]{8,}\b", "<ID>", line)
    return line[:160]


def classify_error(lang: str, err_text: str, code: str) -> tuple[bool, str]:
    """Return (is_intrinsic, category).

    External errors (ToolCallError, timeout, worker-exit, intentional AssertionError)
    are marked is_intrinsic=False.
    """
    low = err_text.lower()
    if any(
        tok in low
        for tok in (
            "toolcallerror",
            "timed out",
            "timeout",
            "worker-exit",
            "worker exit",
            "assertionerror",
            "eacces",
            "enoent",
        )
    ):
        return (False, "external_or_assertion")

    if lang == "python":
        if "syntaxerror" in low or "indentationerror" in low:
            if re.search(r"\b(const|let)\s+[A-Za-z_]", code):
                return (True, "js_in_py")
            return (True, "pure_syntax")
        if "nameerror" in low:
            return (True, "undef_name_ref")
        if any(tok in low for tok in ("typeerror", "attributeerror", "keyerror")):
            return (True, "runtime_type_attr_key")
        return (True, "runtime_other_exc")

    # TypeScript
    if "has already been declared" in low or "redeclare" in low:
        return (True, "redeclare_const_let")
    if "syntaxerror" in low or "unexpected token" in low or "unterminated" in low:
        return (True, "pure_syntax")
    if "referenceerror" in low or "is not defined" in low:
        return (True, "undef_name_ref")
    if "typeerror" in low:
        return (True, "runtime_type_attr_key")
    return (True, "runtime_other_exc")


def has_inline_bash(code: str) -> bool:
    """Heuristic for inline bash/shell invocation inside run_code."""
    return bool(
        re.search(
            r"\b(bash|sh)\s+-c\b|subprocess\.(run|Popen|check_output)|execSync|spawnSync",
            code,
        )
    )


def is_inline_bash_syntax_error(err_text: str) -> bool:
    """Detect shell syntax errors surfaced from inline bash."""
    low = err_text.lower()
    return any(
        tok in low
        for tok in (
            "syntax error near unexpected token",
            "unexpected eof while looking for matching",
            "syntax error: unexpected end of file",
            "bad substitution",
        )
    )


def analyze_sessions(session_files: list[Path]) -> dict[str, Any]:
    """Scan session files and aggregate Python vs TypeScript metrics."""
    stats: dict[str, dict[str, Any]] = {
        "python": {
            "sessions": set(),
            "calls": 0,
            "code_len_sum": 0,
            "total_errors": 0,
            "intrinsic_errors": 0,
            "categories": Counter(),
            "inline_bash_calls": 0,
            "inline_bash_syntax_errors": 0,
            "signatures": defaultdict(Counter),
        },
        "typescript": {
            "sessions": set(),
            "calls": 0,
            "code_len_sum": 0,
            "total_errors": 0,
            "intrinsic_errors": 0,
            "categories": Counter(),
            "inline_bash_calls": 0,
            "inline_bash_syntax_errors": 0,
            "signatures": defaultdict(Counter),
        },
    }

    for sf in session_files:
        try:
            raw = decompress_zstd(sf)
        except Exception:
            continue

        default_lang = "typescript"
        pending_calls: dict[str, tuple[str, str]] = {}

        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue

            etype = ev.get("type")
            data = ev.get("data") or {}

            if etype == "request/header":
                tools = (data.get("header") or {}).get("tools") or []
                for t in tools:
                    if t.get("name") == "run_code":
                        desc = (t.get("description") or "").lower()
                        if "python" in desc and "typescript" not in desc:
                            default_lang = "python"
                        else:
                            default_lang = "typescript"

            elif etype == "tool/call" and data.get("name") == "run_code":
                call_id = data.get("callId") or ""
                args = data.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                if not isinstance(args, dict):
                    args = {}
                code = str(args.get("code") or "")
                lang_raw = str(args.get("language") or default_lang).lower()
                lang = "python" if "py" in lang_raw else "typescript"
                pending_calls[call_id] = (lang, code)

                s = stats[lang]
                s["sessions"].add(str(sf))
                s["calls"] += 1
                s["code_len_sum"] += len(code)
                if has_inline_bash(code):
                    s["inline_bash_calls"] += 1

            elif etype == "tool/result":
                msg = data.get("message") or {}
                call_id = (
                    msg.get("toolCallId")
                    or msg.get("tool_call_id")
                    or data.get("callId")
                    or ""
                )
                if call_id not in pending_calls:
                    continue
                lang, code = pending_calls.pop(call_id)
                err = data.get("error")
                content = msg.get("content")
                text_parts: list[str] = []
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "text":
                            text_parts.append(str(part.get("text") or ""))
                elif isinstance(content, str):
                    text_parts.append(content)
                out_text = "\n".join(text_parts)

                is_err = bool(err) or (
                    isinstance(msg.get("is_error"), bool) and msg.get("is_error")
                )
                if not is_err and (
                    "Traceback (most recent call last):" in out_text
                    or "SyntaxError:" in out_text
                    or "ReferenceError:" in out_text
                    or "TypeError:" in out_text
                ):
                    is_err = True

                if is_err:
                    err_str = str(err) if err else out_text
                    s = stats[lang]
                    s["total_errors"] += 1
                    intrinsic, cat = classify_error(lang, err_str, code)
                    if intrinsic:
                        s["intrinsic_errors"] += 1
                        s["categories"][cat] += 1
                        s["signatures"][cat][anonymize_signature(err_str)] += 1
                    else:
                        s["categories"][cat] += 1
                    if has_inline_bash(code) and is_inline_bash_syntax_error(err_str):
                        s["inline_bash_syntax_errors"] += 1

    out: dict[str, Any] = {"languages": {}, "tests": {}}
    for lang in ("python", "typescript"):
        s = stats[lang]
        n = s["calls"]
        k_int = s["intrinsic_errors"]
        k_tot = s["total_errors"]
        ci_low, ci_high = wilson_ci(k_int, n)
        b_n = s["inline_bash_calls"]
        b_k = s["inline_bash_syntax_errors"]
        out["languages"][lang] = {
            "sessions": len(s["sessions"]),
            "calls": n,
            "avg_code_len": round(s["code_len_sum"] / n, 1) if n else 0.0,
            "total_errors": k_tot,
            "total_error_rate": round(k_tot / n, 6) if n else 0.0,
            "intrinsic_errors": k_int,
            "intrinsic_error_rate": round(k_int / n, 6) if n else 0.0,
            "intrinsic_wilson_95_ci": [round(ci_low, 6), round(ci_high, 6)],
            "categories": dict(s["categories"]),
            "inline_bash_calls": b_n,
            "inline_bash_syntax_errors": b_k,
            "inline_bash_syntax_error_rate": round(b_k / b_n, 6) if b_n else 0.0,
            "top_signatures": {
                cat: [{"sig": sig, "count": cnt} for sig, cnt in ctr.most_common(5)]
                for cat, ctr in s["signatures"].items()
            },
        }

    py = out["languages"]["python"]
    ts = out["languages"]["typescript"]
    out["tests"]["intrinsic_error_rate"] = two_sample_z_test(
        py["intrinsic_errors"], py["calls"], ts["intrinsic_errors"], ts["calls"]
    )
    out["tests"]["inline_bash_syntax_error_rate"] = two_sample_z_test(
        py["inline_bash_syntax_errors"],
        py["inline_bash_calls"],
        ts["inline_bash_syntax_errors"],
        ts["inline_bash_calls"],
    )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze DSH Python vs TS run_code errors.")
    parser.add_argument(
        "--sessions-dir",
        type=Path,
        default=Path.home() / ".dsh" / "sessions",
        help="Path to DSH sessions directory (default: ~/.dsh/sessions)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "data" / "summary.json",
        help="Output JSON path (default: data/summary.json)",
    )
    args = parser.parse_args()

    all_files = sorted(
        args.sessions_dir.glob("**/session.v4.jsonl.zstd"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    recent_files = all_files[:80]

    result = {
        "total_session_files": len(all_files),
        "full_corpus": analyze_sessions(all_files),
        "recent_80_sessions": analyze_sessions(recent_files),
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {args.out} (scanned {len(all_files)} sessions)")


if __name__ == "__main__":
    main()
