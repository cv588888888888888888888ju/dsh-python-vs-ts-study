"""Bridge between dsh_ptc_vericc py_worker and Phase 1 frontend/fast_layer.

Provides cross-call persistent rule caching, symbolic anti-unification rule
learning, and DualGate semantic-invariant guarding for tool-call error recovery.
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from frontend.fast_layer.anti_unify import RuleStore, extract_rule  # noqa: E402
from frontend.fast_layer.dual_gate import DualGate, GateDecision  # noqa: E402


def _collect_leaf_values(obj: Any) -> list[Any]:
    """Collect all primitive leaf values in deterministic order."""
    out: list[Any] = []
    if isinstance(obj, dict):
        for k in sorted(obj.keys(), key=str):
            out.extend(_collect_leaf_values(obj[k]))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            out.extend(_collect_leaf_values(item))
    else:
        out.append(obj)
    return out


def _leaf_multiset(values: list[Any]) -> dict[tuple[str, str], int]:
    """Build a type-preserving multiset key for exact value-preservation checks."""
    counts: dict[tuple[str, str], int] = {}
    for v in values:
        key = (type(v).__name__, repr(v))
        counts[key] = counts.get(key, 0) + 1
    return counts


@dataclass
class BridgeRule:
    tool: str
    error_sig: str
    key_map: dict[str, str] = field(default_factory=dict)
    wrap_key: str | None = None
    unwrap_key: str | None = None
    hits: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "error_sig": self.error_sig,
            "key_map": self.key_map,
            "wrap_key": self.wrap_key,
            "unwrap_key": self.unwrap_key,
            "hits": self.hits,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BridgeRule":
        return cls(
            tool=str(data["tool"]),
            error_sig=str(data.get("error_sig", "*")),
            key_map=dict(data.get("key_map", {})),
            wrap_key=data.get("wrap_key"),
            unwrap_key=data.get("unwrap_key"),
            hits=int(data.get("hits", 0)),
        )


class FastLayerBridge:
    """Persistent, DualGate-guarded fast-layer bridge for per-call PTC workers."""

    def __init__(self, store_path: str | None = None, enabled: bool = True) -> None:
        self.enabled = enabled
        self.store_path = store_path
        self.rules: list[BridgeRule] = []
        self._anti_unify_store = RuleStore()
        self._dual_gate = DualGate()
        self.stats: dict[str, Any] = {
            "attempts": 0,
            "hits": 0,
            "rejected": 0,
            "latencies_ms": [],
        }
        if self.store_path and os.path.exists(self.store_path):
            self._load()

    def _load(self) -> None:
        if not self.store_path:
            return
        try:
            with open(self.store_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            self.rules = [BridgeRule.from_dict(r) for r in raw.get("rules", [])]
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            self.rules = []

    def save(self) -> None:
        if not self.store_path:
            return
        parent = os.path.dirname(os.path.abspath(self.store_path))
        os.makedirs(parent, exist_ok=True)
        tmp_path = f"{self.store_path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump({"rules": [r.to_dict() for r in self.rules]}, fh, separators=(",", ":"))
        os.replace(tmp_path, self.store_path)

    @staticmethod
    def _to_call_code(ns: str, member: str, payload: dict[str, Any]) -> str:
        flat = payload
        if len(payload) == 1:
            only_v = next(iter(payload.values()))
            if isinstance(only_v, dict):
                flat = only_v
        args = ", ".join(f"{k}={repr(flat[k])}" for k in sorted(flat.keys()))
        return f"{ns}.{member}({args})"

    def validate_patch(
        self,
        ns: str,
        member: str,
        bad_payload: Any,
        candidate_payload: Any,
        rule_tool: str | None = None,
    ) -> GateDecision:
        """Run DualGate + strict payload semantic-invariant checks."""
        expected_tool = f"{ns}.{member}"
        if rule_tool is not None and rule_tool != expected_tool:
            return GateDecision(
                allowed=False,
                reason=f"tool_mismatch: expected {expected_tool}, got {rule_tool}",
                static_ok=False,
                edit_lock_ok=False,
                runtime_ok=False,
                edit_distance=0,
            )

        if not isinstance(bad_payload, dict) or not isinstance(candidate_payload, dict):
            return GateDecision(
                allowed=False,
                reason="payload_not_dict",
                static_ok=False,
                edit_lock_ok=False,
                runtime_ok=False,
                edit_distance=0,
            )

        bad_leaves = _leaf_multiset(_collect_leaf_values(bad_payload))
        cand_leaves = _leaf_multiset(_collect_leaf_values(candidate_payload))
        if bad_leaves != cand_leaves:
            return GateDecision(
                allowed=False,
                reason="semantic_invariant_violation: leaf values or types altered/dropped/invented",
                static_ok=True,
                edit_lock_ok=False,
                runtime_ok=False,
                edit_distance=0,
            )

        bad_code = self._to_call_code(ns, member, bad_payload)
        cand_code = self._to_call_code(ns, member, candidate_payload)
        return self._dual_gate.verify_and_learn(
            self._anti_unify_store, bad_code, cand_code, "*", lambda _c: True
        )

    def learn(
        self,
        ns: str,
        member: str,
        bad_payload: dict[str, Any],
        good_payload: dict[str, Any],
        error_sig: str = "*",
    ) -> GateDecision:
        """Learn a schema-drift rule via anti-unification if DualGate approves."""
        tool = f"{ns}.{member}"
        decision = self.validate_patch(ns, member, bad_payload, good_payload, rule_tool=tool)
        if not decision.allowed:
            self.stats["rejected"] += 1
            return decision

        # Also extract symbolic anti-unification rule from Phase 1 engine
        bad_code = self._to_call_code(ns, member, bad_payload)
        good_code = self._to_call_code(ns, member, good_payload)
        au_rule = extract_rule(bad_code, good_code, error_sig=error_sig)
        self._anti_unify_store.add_rule(au_rule)

        key_map: dict[str, str] = {}
        wrap_key: str | None = None
        unwrap_key: str | None = None

        # Detect simple unwrap: bad={"params": {...}} -> good={...}
        if len(bad_payload) == 1:
            only_k, only_v = next(iter(bad_payload.items()))
            if isinstance(only_v, dict) and _leaf_multiset(_collect_leaf_values(only_v)) == _leaf_multiset(
                _collect_leaf_values(good_payload)
            ):
                unwrap_key = only_k
                src_dict = only_v
            else:
                src_dict = bad_payload
        else:
            src_dict = bad_payload

        # Detect simple wrap: bad={...} -> good={"params": {...}}
        if len(good_payload) == 1 and unwrap_key is None:
            only_gk, only_gv = next(iter(good_payload.items()))
            if isinstance(only_gv, dict) and _leaf_multiset(_collect_leaf_values(src_dict)) == _leaf_multiset(
                _collect_leaf_values(only_gv)
            ):
                wrap_key = only_gk
                dst_dict = only_gv
            else:
                dst_dict = good_payload
        else:
            dst_dict = good_payload

        # Match renamed keys by exact (type, repr) value correspondence
        used_dst: set[str] = set()
        for bk, bv in src_dict.items():
            if bk in dst_dict and (type(bv).__name__, repr(bv)) == (
                type(dst_dict[bk]).__name__,
                repr(dst_dict[bk]),
            ):
                used_dst.add(bk)
                continue
            for gk, gv in dst_dict.items():
                if gk in used_dst:
                    continue
                if (type(bv).__name__, repr(bv)) == (type(gv).__name__, repr(gv)):
                    key_map[bk] = gk
                    used_dst.add(gk)
                    break

        rule = BridgeRule(
            tool=tool,
            error_sig=error_sig,
            key_map=key_map,
            wrap_key=wrap_key,
            unwrap_key=unwrap_key,
        )
        # Deduplicate
        for existing in self.rules:
            if (
                existing.tool == rule.tool
                and existing.error_sig == rule.error_sig
                and existing.key_map == rule.key_map
                and existing.wrap_key == rule.wrap_key
                and existing.unwrap_key == rule.unwrap_key
            ):
                return decision
        self.rules.append(rule)
        self.save()
        return decision

    def _apply_rule(self, rule: BridgeRule, payload: dict[str, Any]) -> dict[str, Any] | None:
        work = payload
        if rule.unwrap_key is not None:
            inner = work.get(rule.unwrap_key)
            if not isinstance(inner, dict):
                return None
            work = inner

        rewritten: dict[str, Any] = {}
        changed = rule.unwrap_key is not None or rule.wrap_key is not None
        for k, v in work.items():
            new_k = rule.key_map.get(k, k)
            if new_k != k:
                changed = True
            if new_k in rewritten:
                return None
            rewritten[new_k] = v

        if not changed:
            return None

        if rule.wrap_key is not None:
            rewritten = {rule.wrap_key: rewritten}
        return rewritten

    def match_and_rewrite(
        self,
        ns: str,
        member: str,
        payload: Any,
        error_msg: str,
    ) -> tuple[dict[str, Any] | None, GateDecision | None]:
        """Match a learned rule and validate the rewritten payload through DualGate."""
        if not self.enabled or not isinstance(payload, dict):
            return None, None

        t0 = time.perf_counter()
        self.stats["attempts"] += 1
        tool = f"{ns}.{member}"
        try:
            for rule in self.rules:
                if rule.tool != tool:
                    continue
                if rule.error_sig != "*" and rule.error_sig not in error_msg:
                    continue
                candidate = self._apply_rule(rule, payload)
                if candidate is None:
                    continue
                decision = self.validate_patch(ns, member, payload, candidate, rule_tool=rule.tool)
                if decision.allowed:
                    rule.hits += 1
                    self.stats["hits"] += 1
                    return candidate, decision
                self.stats["rejected"] += 1
                return None, decision
            return None, None
        finally:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.stats["latencies_ms"].append(elapsed_ms)
