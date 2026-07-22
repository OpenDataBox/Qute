from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class StateEvent:
    task_id: str
    action: str
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp_ms: int = field(default_factory=lambda: int(time.time() * 1000))


class SchedulerStateStore:
    """调度状态存储 + 调用日志记录。"""

    __slots__ = ("_state", "_logs")

    def __init__(self) -> None:
        self._state: dict[str, str] = {}
        self._logs: list[StateEvent] = []

    def set_state(self, task_id: str, state: str) -> None:
        self._state[task_id] = state
        self.log(task_id, "set_state", {"state": state})

    def get_state(self, task_id: str) -> str | None:
        state = self._state.get(task_id)
        self.log(task_id, "get_state", {"state": state})
        return state

    def log(self, task_id: str, action: str, payload: dict[str, Any] | None = None) -> None:
        self._logs.append(StateEvent(task_id=task_id, action=action, payload=payload or {}))

    def get_logs(self, *, task_id: str | None = None) -> list[StateEvent]:
        if task_id is None:
            return list(self._logs)
        return [event for event in self._logs if event.task_id == task_id]

    def summary(self) -> dict[str, Any]:
        return {
            "tasks": dict(self._state),
            "log_size": len(self._logs),
        }
