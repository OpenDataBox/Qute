from __future__ import annotations

import math

from qute.api.contracts import ResourceEstimate
from qute.api.query_result import QuantumTask


def estimate_task_resources(task: QuantumTask, *, max_qubits: int, max_depth: int,
                            noise_factor: float = 0.0, available: bool = True) -> ResourceEstimate:
    probabilities = task.payload.get("probabilities", {})
    state_count = max(2, len(probabilities) if isinstance(probabilities, dict) else 2)
    logical = max(1, int(math.ceil(math.log2(state_count))))
    depth = int(task.payload.get("circuit_depth", 4 * logical + 2))
    two_qubit = int(task.payload.get("two_qubit_gate_count", max(0, depth - logical)))
    physical = int(math.ceil(logical * (1.0 + noise_factor)))
    reasons: list[str] = []
    if not available: reasons.append("backend unavailable")
    if physical > min(max_qubits, int(task.resource_budget.get("max_qubits", max_qubits))): reasons.append("qubit budget exceeded")
    if depth > min(max_depth, int(task.resource_budget.get("max_depth", max_depth))): reasons.append("depth budget exceeded")
    if two_qubit > int(task.resource_budget.get("max_two_qubit_gates", 10_000)): reasons.append("two-qubit gate budget exceeded")
    estimate = ResourceEstimate(
        logical_qubits=logical, physical_qubits=physical, circuit_depth=depth,
        two_qubit_gate_count=two_qubit, shots=task.shots,
        estimated_prepare_time_ms=0.03 * state_count,
        estimated_compile_time_ms=0.05 * depth,
        estimated_submit_time_ms=0.05,
        estimated_execution_time_ms=0.00002 * task.shots * max(1, depth),
        estimated_measurement_time_ms=0.00005 * task.shots,
        estimated_postprocess_time_ms=0.0001 * task.shots,
        backend_feasible=not reasons, feasibility_reasons=reasons,
    )
    if estimate.estimated_e2e_latency_ms > float(task.resource_budget.get("max_latency_ms", float("inf"))):
        estimate.backend_feasible = False
        estimate.feasibility_reasons.append("latency budget exceeded")
    return estimate
