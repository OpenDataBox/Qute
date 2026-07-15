from __future__ import annotations

from qute.api.contracts import ResourceEstimate
from qute.api.query_request import QueryRequest


def candidate_costs(request: QueryRequest, quantum: ResourceEstimate, *, cache_hit: bool) -> dict[str, float]:
    row_count = len(request.rows)
    classical = 0.004 * row_count + 0.02 * len(request.filters)
    tn = 0.0035 * row_count + 0.5
    prepare = 0.0 if cache_hit else quantum.estimated_prepare_time_ms
    compile_cost = quantum.estimated_compile_time_ms / (4 if cache_hit else 1)
    qcost = quantum.estimated_e2e_latency_ms - quantum.estimated_prepare_time_ms - quantum.estimated_compile_time_ms + prepare + compile_cost
    fallback_probability = max(0.0, 1.0 - (1.0 if quantum.backend_feasible else 0.0))
    hybrid = qcost + 0.25 * classical + fallback_probability * classical
    return {"classical_exact": classical, "classical_tn": tn, "quantum": qcost, "hybrid": hybrid}
