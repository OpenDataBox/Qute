from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

from qute.api.contracts import QualityContract
from qute.api.query_request import QueryRequest

from .classical_executor import execute_classical


def execute_tn_approximation(request: QueryRequest) -> tuple[Any, QualityContract]:
    """Deterministic local TN surrogate path; replaceable by TNWorkloadService contraction."""
    sample_limit = int(request.metadata.get("tn_sample_limit", 256))
    if len(request.rows) <= sample_limit:
        sample = request.rows
    else:
        stride = max(1, len(request.rows) // sample_limit)
        sample = request.rows[::stride][:sample_limit]
    sample_request = replace(request, rows=sample)
    value = execute_classical(sample_request)
    aggregate = str(request.aggregate.get("type", "count")).lower()
    if aggregate in {"count", "sum", "qestimate"} and sample:
        value = float(value) * len(request.rows) / len(sample)
    error = 1.0 / math.sqrt(max(1, len(sample)))
    quality = QualityContract(
        estimated_error=error, confidence_level=0.95,
        confidence_interval=None, estimated_fidelity=max(0.0, 1.0 - error),
        success_probability=max(0.0, 1.0 - error), shots=0,
        error_budget=float(request.quality_budget.get("max_error", 0.05)),
        confidence_threshold=float(request.quality_budget.get("min_confidence", 0.95)),
        success_threshold=float(request.quality_budget.get("min_success_probability", 0.8)),
    )
    return value, quality
