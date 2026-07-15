"""Immutable events emitted by execution and monitoring components."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from .status import TaskStatus

EventKind = Literal["task_state", "task_completed", "alert"]


@dataclass(frozen=True, slots=True)
class Event:
    event_id: str
    kind: EventKind
    timestamp_ms: int
    source: str
    trace_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TaskStateEvent(Event):
    task_id: str = ""
    status: TaskStatus = TaskStatus.QUEUED
    detail: str = ""


@dataclass(frozen=True, slots=True)
class TaskCompletedEvent(Event):
    task_id: str = ""
    status: TaskStatus = TaskStatus.SUCCEEDED
    result_ref: str | None = None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class AlertEvent(Event):
    component: str = ""
    severity: Literal["warning", "critical"] = "warning"
    message: str = ""
