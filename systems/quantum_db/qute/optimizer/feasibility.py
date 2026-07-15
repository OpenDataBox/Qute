from __future__ import annotations

import math

from qute.api.contracts import ResourceEstimate
from qute.api.query_request import QueryRequest


def check_feasibility(estimate: ResourceEstimate, request: QueryRequest) -> tuple[bool, list[str]]:
    reasons = list(estimate.feasibility_reasons)
    budget = request.resource_budget
    if estimate.physical_qubits > int(budget.get("max_qubits", estimate.physical_qubits)): reasons.append("physical qubits exceed request budget")
    if estimate.circuit_depth > int(budget.get("max_depth", estimate.circuit_depth)): reasons.append("circuit depth exceeds request budget")
    if estimate.two_qubit_gate_count > int(budget.get("max_two_qubit_gates", estimate.two_qubit_gate_count)): reasons.append("two-qubit gates exceed request budget")
    if estimate.shots > int(budget.get("max_shots", estimate.shots)): reasons.append("shots exceed request budget")
    if estimate.estimated_e2e_latency_ms > float(budget.get("max_latency_ms", estimate.estimated_e2e_latency_ms)): reasons.append("latency exceeds request budget")
    predicted_sampling_error = 1.0 / math.sqrt(max(1, estimate.shots))
    if predicted_sampling_error > float(request.quality_budget.get("max_error", 1.0)):
        reasons.append("predicted sampling error exceeds quality budget")
    return estimate.backend_feasible and not reasons, list(dict.fromkeys(reasons))
