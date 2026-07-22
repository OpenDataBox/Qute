from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Lane = Literal["command", "event", "data", "status"]
MetricCategory = Literal["resource", "performance", "custom"]
HealthLevel = Literal["healthy", "warning", "critical", "unknown"]


@dataclass(slots=True, frozen=True)
class MessageDTO:
    message_id: str
    lane: Lane
    name: str
    payload: Any = None
    timestamp_ms: int = 0
    source: str | None = None
    target: str | None = None
    trace_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class RequestDTO:
    request_id: str
    user_id: str
    request_type: str
    raw_text: str
    structured_params: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None
    deadline_ms: int | None = None
    priority_hint: str | None = None


@dataclass(slots=True, frozen=True)
class TaskDTO:
    task_id: str
    priority: int = 0
    dependencies: tuple[str, ...] = ()
    payload: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class TaskStateDTO:
    task_id: str
    state: str
    updated_at: float
    detail: str = ""
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class MetricDTO:
    component: str
    category: MetricCategory
    name: str
    value: float
    timestamp: float


@dataclass(slots=True, frozen=True)
class HealthDTO:
    component: str
    level: HealthLevel
    updated_at: float
    detail: str = ""


@dataclass(slots=True, frozen=True)
class ErrorDTO:
    code: str
    message: str
    detail: str = ""
    retryable: bool = False
    cause_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class AckDTO:
    ok: bool
    message_id: str
    timestamp_ms: int
    error: ErrorDTO | None = None
