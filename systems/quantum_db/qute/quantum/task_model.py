from __future__ import annotations

import uuid
from typing import Any

from qute.api.query_result import QuantumTask


SUPPORTED_OPERATORS = frozenset({"QEXPECT", "QMEASURE", "QSIMILARITY", "QESTIMATE"})


def make_task(operator: str, payload: dict[str, Any], *, shots: int, seed: int,
              quality_budget: dict[str, float], resource_budget: dict[str, float]) -> QuantumTask:
    normalized = operator.strip().upper()
    if normalized not in SUPPORTED_OPERATORS:
        raise ValueError(f"unsupported quantum operator: {operator}")
    if shots <= 0 or shots > int(resource_budget.get("max_shots", shots)):
        raise ValueError("shots must be positive and within max_shots")
    return QuantumTask(str(uuid.uuid4()), normalized, dict(payload), shots, seed,
                       dict(quality_budget), dict(resource_budget))
