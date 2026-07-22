from __future__ import annotations

import uuid
from dataclasses import dataclass

from qute.api.query_request import QueryRequest


@dataclass(frozen=True, slots=True)
class LogicalPlan:
    plan_id: str
    source: str
    filters: tuple[dict, ...]
    group_by: tuple[str, ...]
    aggregate: dict
    quantum_operator: str


def build_logical_plan(request: QueryRequest) -> LogicalPlan:
    aggregate_type = str(request.aggregate.get("type", "count")).upper()
    operator = aggregate_type if aggregate_type.startswith("Q") else "QESTIMATE"
    return LogicalPlan(str(uuid.uuid4()), request.source, tuple(request.filters), tuple(request.group_by),
                       dict(request.aggregate), operator)
