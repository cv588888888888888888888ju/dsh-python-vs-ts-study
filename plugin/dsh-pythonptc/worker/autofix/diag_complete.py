"""Zero-LLM IDE-grade diagnostic and signature completion cards."""

from __future__ import annotations

import difflib
import inspect
from collections.abc import Mapping
from typing import Any


def _clip(text: str, limit: int = 395) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def build_diagnostic_card(
    exc: BaseException | str,
    *,
    target_obj: Any = None,
    attr_or_key: str | None = None,
    scope_names: list[str] | tuple[str, ...] | None = None,
    tool_schemas: Mapping[str, Mapping[str, Any]] | None = None,
    tool_name: str | None = None,
) -> str:
    """Generate a compact (<400 chars) [VeriCC:complete] diagnostic card."""
    exc_type = type(exc).__name__ if isinstance(exc, BaseException) else "Error"
    exc_msg = str(exc)

    if exc_type == "AttributeError" and target_obj is not None:
        attrs = [a for a in dir(target_obj) if not a.startswith("__")]
        query = attr_or_key or exc_msg.split("'")[-2] if "'" in exc_msg else ""
        matches = difflib.get_close_matches(query, attrs, n=3, cutoff=0.4)
        hint = ", ".join(matches) if matches else ", ".join(attrs[:5])
        return _clip(f"[VeriCC:complete] AttributeError: did you mean: {hint}")

    if exc_type == "TypeError" and target_obj is not None and callable(target_obj):
        try:
            sig = str(inspect.signature(target_obj))
        except (ValueError, TypeError):
            sig = "(...)"
        name = getattr(target_obj, "__name__", type(target_obj).__name__)
        return _clip(f"[VeriCC:complete] TypeError: {name}{sig}")

    if exc_type == "KeyError" and isinstance(target_obj, Mapping):
        keys = [str(k) for k in target_obj.keys()]
        query = attr_or_key or exc_msg.strip("'\"")
        matches = difflib.get_close_matches(query, keys, n=3, cutoff=0.4)
        hint = ", ".join(matches) if matches else ", ".join(keys[:5])
        return _clip(f"[VeriCC:complete] KeyError: valid keys: {hint}")

    if exc_type == "NameError":
        query = attr_or_key or (exc_msg.split("'")[1] if "'" in exc_msg else "")
        pool = list(scope_names) if scope_names else []
        matches = difflib.get_close_matches(query, pool, n=3, cutoff=0.4)
        hint = ", ".join(matches) if matches else "check spelling or import"
        return _clip(f"[VeriCC:complete] NameError '{query}': {hint}")

    if (exc_type == "ToolCallError" or tool_name) and tool_schemas:
        schema = tool_schemas.get(tool_name or "", {})
        props = list((schema.get("properties") or {}).keys())
        req = list(schema.get("required") or [])
        return _clip(
            f"[VeriCC:complete] {tool_name or 'tool'} required={req} fields={props[:6]}"
        )

    return _clip(f"[VeriCC:complete] {exc_type}: {exc_msg}")
