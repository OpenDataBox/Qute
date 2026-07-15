from __future__ import annotations

import time
import uuid
from typing import Any, Mapping

_REQUEST_TYPES: frozenset[str] = frozenset(("query", "analysis", "control", "admin"))

_TASK_KIND_BY_REQUEST: dict[str, str] = {
    "query": "read",
    "analysis": "analyze",
    "control": "mutate",
    "admin": "governance",
}

# Route hints only describe capabilities/preferences and avoid binding to any concrete executor.
_ROUTE_HINTS_BY_REQUEST: dict[str, tuple[str, ...]] = {
    "query": ("low_latency", "tn_candidate", "hybrid_allowed"),
    "analysis": ("throughput", "hybrid_preferred", "quantum_candidate"),
    "control": ("ordered_execution", "state_transition", "tn_candidate"),
    "admin": ("audit_required", "privileged", "tn_candidate"),
}

_PRIORITY_ALIASES: dict[str, str] = {
    "p0": "urgent",
    "p1": "high",
    "p2": "normal",
    "p3": "low",
}


def build_ir(request: Any, *, now_ms: int | None = None) -> dict[str, Any]:
    """
    Build a compact internal IR from parsed request data.

    The returned structure is intentionally JSON-serializable and execution-engine agnostic.
    """
    request_id = _to_optional_str(_read_field(request, "request_id")) or uuid.uuid4().hex
    user_id = _to_optional_str(_read_field(request, "user_id")) or ""
    raw_text = _to_optional_str(_read_field(request, "raw_text")) or ""

    params = _to_plain_dict(_read_field(request, "structured_params"))
    request_type = _normalize_request_type(
        _to_optional_str(_read_field(request, "request_type"))
        or _to_optional_str(params.get("request_type"))
    )

    session_id = (
        _to_optional_str(_read_field(request, "session_id"))
        or _to_optional_str(params.get("session_id"))
        or _to_optional_str(params.get("session"))
    )

    deadline_ms = _to_optional_int(_read_field(request, "deadline_ms"))
    if deadline_ms is None:
        deadline_ms = _to_optional_int(params.get("deadline_ms"))
    if deadline_ms is None:
        deadline_ms = _to_optional_int(params.get("deadline"))
    if deadline_ms is None:
        deadline_ms = _to_optional_int(params.get("timeout_ms"))

    priority_hint = (
        _to_optional_str(_read_field(request, "priority_hint"))
        or _to_optional_str(params.get("priority_hint"))
        or _to_optional_str(params.get("priority"))
    )
    priority_hint = _normalize_priority(priority_hint)

    created_at_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    ir_id = f"ir_{request_id}"
    task_id = f"task_{request_id}"
    route_hints = list(_ROUTE_HINTS_BY_REQUEST.get(request_type, ("tn_candidate",)))

    constraints: dict[str, Any] = {}
    if deadline_ms is not None:
        constraints["deadline_ms"] = deadline_ms
    if priority_hint is not None:
        constraints["priority_hint"] = priority_hint

    metadata: dict[str, Any] = {"created_at_ms": created_at_ms}
    if session_id is not None:
        metadata["session_id"] = session_id

    return {
        "ir_version": 1,
        "ir_id": ir_id,
        "request": {
            "request_id": request_id,
            "user_id": user_id,
            "request_type": request_type,
        },
        "tasks": [
            {
                "task_id": task_id,
                "kind": _TASK_KIND_BY_REQUEST[request_type],
                "description": raw_text,
                "params": params,
                "constraints": constraints,
                "route_hints": route_hints,
                "depends_on": [],
            }
        ],
        "metadata": metadata,
    }


def _read_field(source: Any, name: str) -> Any:
    if isinstance(source, Mapping):
        return source.get(name)
    return getattr(source, name, None)


def _to_plain_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value.copy()
    if isinstance(value, Mapping):
        return dict(value)
    return {}


def _normalize_request_type(value: str | None) -> str:
    if value is None:
        return "query"
    lowered = value.strip().casefold()
    return lowered if lowered in _REQUEST_TYPES else "query"


def _normalize_priority(value: str | None) -> str | None:
    if value is None:
        return None
    lowered = value.strip().casefold()
    return _PRIORITY_ALIASES.get(lowered, lowered) or None


def _to_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_optional_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text and (text.isdigit() or (text[0] in "+-" and text[1:].isdigit())):
            try:
                return int(text)
            except ValueError:
                return None
    return None
