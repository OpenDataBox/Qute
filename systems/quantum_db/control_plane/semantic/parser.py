from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping

REQUEST_TYPES: tuple[str, ...] = ("query", "analysis", "control", "admin")

_KV_PATTERN = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*)\s*[:=]\s*([^,;\n]+)")
_WS_PATTERN = re.compile(r"\s+")

_TYPE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "admin": (
        "admin",
        "permission",
        "role",
        "quota",
        "tenant",
        "audit",
        "policy",
        "权限",
        "配额",
        "租户",
    ),
    "control": (
        "start",
        "stop",
        "pause",
        "resume",
        "restart",
        "cancel",
        "enable",
        "disable",
        "switch",
        "configure",
        "set",
        "启动",
        "停止",
        "暂停",
        "恢复",
        "取消",
        "配置",
    ),
    "analysis": (
        "analyze",
        "analysis",
        "diagnose",
        "why",
        "reason",
        "root cause",
        "benchmark",
        "profile",
        "compare",
        "forecast",
        "分析",
        "诊断",
        "原因",
        "对比",
    ),
    "query": ("query", "find", "search", "get", "show", "list", "查", "查询", "检索"),
}

_ALU_SYNONYMS: dict[str, tuple[str, ...]] = {
    "wloc": ("local orthogonal", "rebase", "local"),
    "wbrick": ("brickwall", "two-site", "two site"),
    "wtree": ("tree", "ht", "ttn"),
    "wstar": ("rydberg star", "constraint", "star"),
    "wsym": ("symmetric", "dicke", "weight"),
}


@dataclass
class UserRequest:
    request_id: str
    user_id: str
    request_type: str
    raw_text: str
    structured_params: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None
    deadline_ms: int | None = None
    priority_hint: str | None = None


def parse_user_request(
    raw_text: str,
    user_id: str,
    *,
    request_id: str | None = None,
    request_type: str | None = None,
    structured_params: Mapping[str, Any] | None = None,
    session_id: str | None = None,
    deadline_ms: int | None = None,
    priority_hint: str | None = None,
) -> UserRequest:
    text = _normalize_text(raw_text)
    params: dict[str, Any] = dict(structured_params or {})
    parsed_payload = _extract_payload(text)
    if parsed_payload:
        params.update(parsed_payload)
    if "structure_prior" not in params:
        inferred = _infer_structure_prior(params.get("requested_alu"))
        if inferred is not None:
            params["structure_prior"] = inferred

    resolved_type = _resolve_request_type(text, request_type, params)

    if session_id is None:
        session_id = _to_optional_str(params.get("session_id") or params.get("session"))
    if deadline_ms is None:
        deadline_ms = _to_optional_int(
            params.get("deadline_ms") or params.get("deadline") or params.get("timeout_ms")
        )
    if priority_hint is None:
        priority_hint = _to_optional_str(params.get("priority_hint") or params.get("priority"))

    return UserRequest(
        request_id=request_id or uuid.uuid4().hex,
        user_id=user_id,
        request_type=resolved_type,
        raw_text=text,
        structured_params=params,
        session_id=session_id,
        deadline_ms=deadline_ms,
        priority_hint=priority_hint,
    )


def _normalize_text(raw_text: str) -> str:
    return _WS_PATTERN.sub(" ", raw_text).strip()


def _extract_payload(text: str) -> dict[str, Any]:
    if not text:
        return {}

    first = text[0]
    if first == "{" and text[-1] == "}":
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    out: dict[str, Any] = {}
    for key, raw in _KV_PATTERN.findall(text):
        out[key] = _parse_scalar(raw.strip())

    alu = _extract_requested_alu(text)
    if alu is not None and "requested_alu" not in out:
        out["requested_alu"] = alu

    auto_fallback = _extract_allow_auto_fallback(text)
    if auto_fallback is not None and "allow_auto_fallback" not in out:
        out["allow_auto_fallback"] = auto_fallback

    if "structure_prior" not in out:
        out["structure_prior"] = _infer_structure_prior(out.get("requested_alu"))
    return out


def _extract_requested_alu(text: str) -> str | None:
    lowered = text.casefold()
    matched: list[tuple[int, str]] = []
    for alu_name, tokens in _ALU_SYNONYMS.items():
        for token in tokens:
            pos = lowered.find(token)
            if pos >= 0:
                matched.append((pos, alu_name))
                break
    if not matched:
        return None
    matched.sort(key=lambda item: item[0])
    return matched[0][1]


def _extract_allow_auto_fallback(text: str) -> bool | None:
    lowered = text.casefold()
    if any(token in lowered for token in ("disable auto fallback", "no fallback", "forbid fallback", "strict")):
        return False
    if any(token in lowered for token in ("allow auto fallback", "auto fallback", "fallback ok", "fallback allowed")):
        return True
    return None


def _infer_structure_prior(requested_alu: Any) -> str | None:
    if not isinstance(requested_alu, str):
        return None
    table = {
        "wloc": "local",
        "wbrick": "local",
        "wtree": "tree",
        "wstar": "constraint",
        "wsym": "symmetry",
    }
    return table.get(requested_alu)


def _parse_scalar(raw: str) -> Any:
    if not raw:
        return raw
    if (raw[0] == raw[-1]) and raw[0] in ("'", '"') and len(raw) >= 2:
        return raw[1:-1]

    lower = raw.casefold()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("none", "null"):
        return None

    if raw.isdigit() or (raw[0] in "+-" and raw[1:].isdigit()):
        try:
            return int(raw)
        except ValueError:
            return raw

    try:
        return float(raw)
    except ValueError:
        return raw


def _resolve_request_type(
    text: str, explicit_type: str | None, params: Mapping[str, Any]
) -> str:
    if explicit_type in REQUEST_TYPES:
        return explicit_type

    param_type = params.get("request_type")
    if isinstance(param_type, str) and param_type in REQUEST_TYPES:
        return param_type

    lowered = text.casefold()
    scores = {
        kind: sum(1 for token in tokens if token in lowered)
        for kind, tokens in _TYPE_KEYWORDS.items()
    }
    scores["query"] += 1

    return max(REQUEST_TYPES, key=lambda item: scores.get(item, 0))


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
        value = value.strip()
        if value and (value.isdigit() or (value[0] in "+-" and value[1:].isdigit())):
            try:
                return int(value)
            except ValueError:
                return None
    return None
