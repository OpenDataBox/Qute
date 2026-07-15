from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class QualityContract:
    estimated_error: float | None = None
    confidence_interval: tuple[float, float] | None = None
    confidence_level: float | None = None
    estimated_fidelity: float | None = None
    success_probability: float | None = None
    shots: int = 0
    error_budget: float = 0.05
    confidence_threshold: float = 0.95
    success_threshold: float = 0.8

    def satisfied(self) -> tuple[bool, list[str]]:
        failures: list[str] = []
        if self.estimated_error is not None and self.estimated_error > self.error_budget:
            failures.append("estimated_error exceeds error_budget")
        if self.confidence_level is not None and self.confidence_level < self.confidence_threshold:
            failures.append("confidence below threshold")
        if self.success_probability is not None and self.success_probability < self.success_threshold:
            failures.append("success_probability below threshold")
        if self.estimated_fidelity is not None and self.estimated_fidelity < self.success_threshold:
            failures.append("estimated_fidelity below threshold")
        return not failures, failures


@dataclass(slots=True)
class ResourceEstimate:
    logical_qubits: int = 0
    physical_qubits: int = 0
    circuit_depth: int = 0
    two_qubit_gate_count: int = 0
    shots: int = 0
    estimated_prepare_time_ms: float = 0.0
    estimated_compile_time_ms: float = 0.0
    estimated_submit_time_ms: float = 0.0
    estimated_queue_time_ms: float = 0.0
    estimated_execution_time_ms: float = 0.0
    estimated_measurement_time_ms: float = 0.0
    estimated_postprocess_time_ms: float = 0.0
    backend_feasible: bool = True
    feasibility_reasons: list[str] = field(default_factory=list)

    @property
    def estimated_e2e_latency_ms(self) -> float:
        return sum((self.estimated_prepare_time_ms, self.estimated_compile_time_ms,
                    self.estimated_submit_time_ms, self.estimated_queue_time_ms,
                    self.estimated_execution_time_ms, self.estimated_measurement_time_ms,
                    self.estimated_postprocess_time_ms))


@dataclass(slots=True)
class TimingBreakdown:
    plan_ms: float = 0.0
    prepare_ms: float = 0.0
    compile_ms: float = 0.0
    submit_ms: float = 0.0
    queue_ms: float = 0.0
    execute_ms: float = 0.0
    measure_ms: float = 0.0
    postprocess_ms: float = 0.0
    validation_ms: float = 0.0
    fallback_ms: float = 0.0

    @property
    def e2e_ms(self) -> float:
        return sum(asdict(self).values())


@dataclass(slots=True)
class BatchMetrics:
    batch_id: str
    batch_size: int
    batch_wait_time_ms: float
    batch_execution_time_ms: float
    amortized_compile_time_ms: float
    amortized_prepare_time_ms: float
    compatibility_key: str


@dataclass(slots=True)
class FallbackDecision:
    triggered: bool = False
    reason: str | None = None
    from_path: str | None = None
    to_path: str = "classical_exact"
    error_code: str | None = None


@dataclass(slots=True)
class ArtifactMetadata:
    artifact_id: str
    state: str
    data_source: str
    data_version: str
    encoding_version: str
    circuit_version: str
    observable: str
    backend: str
    noise_model: str
    transpilation_config: str
    shots: int
    created_at: float
    last_used_at: float
    reuse_count: int = 0


@dataclass(slots=True)
class ExecutionPlan:
    plan_id: str
    policy: str
    selected_path: str
    candidate_path_costs: dict[str, float]
    resource_estimate: ResourceEstimate
    reason: str


@dataclass(slots=True)
class ExecutionTrace:
    query_id: str
    plan_id: str
    selected_path: str
    candidate_paths: list[str]
    quality_contract: QualityContract
    resource_estimate: ResourceEstimate
    backend: str
    timing_breakdown: TimingBreakdown
    fallback_triggered: bool
    fallback_reason: str | None
    final_result_type: str
    result_error_if_known: float | None
    candidate_path_costs: dict[str, float] = field(default_factory=dict)
    cache_hit: bool = False
    artifact_id: str | None = None
    structured_error: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self) | {"timing_breakdown": asdict(self.timing_breakdown) | {"e2e_ms": self.timing_breakdown.e2e_ms}}
