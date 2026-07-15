from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .contracts import ExecutionTrace, QualityContract, ResourceEstimate


@dataclass(slots=True)
class QuantumTask:
    task_id: str
    operator: str
    payload: dict[str, Any]
    shots: int
    seed: int
    quality_budget: dict[str, float]
    resource_budget: dict[str, float]


@dataclass(slots=True)
class QuantumResult:
    task_id: str
    backend: str
    value: Any
    histogram: dict[str, int]
    quality: QualityContract
    resources: ResourceEstimate
    timings_ms: dict[str, float] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class QueryResult:
    query_id: str
    value: Any
    result_type: str
    exact: bool
    quality: QualityContract
    trace: ExecutionTrace

    def to_dict(self) -> dict[str, Any]:
        return {"query_id": self.query_id, "value": self.value, "result_type": self.result_type,
                "exact": self.exact, "quality": asdict(self.quality), "trace": self.trace.to_dict()}
