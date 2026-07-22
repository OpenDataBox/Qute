from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ExecutionBackend = Literal["classical", "tn", "quantum", "hybrid"]


@dataclass(frozen=True, slots=True)
class ExecuteQueryCommand:
    query_id: str
    relational_ir: dict[str, Any]
    backend: ExecutionBackend
    timeout_ms: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CancelTaskCommand:
    task_id: str
    reason: str = "user_requested"
