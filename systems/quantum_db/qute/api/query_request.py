from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ExecutionPolicy(StrEnum):
    C0_CLASSICAL = "C0"
    C1_MANUAL_HYBRID = "C1"
    C2_STATIC = "C2"
    C3_ADAPTIVE = "C3"


class OptimizationStrategy(StrEnum):
    QUANTUM_FIRST = "quantum-first"
    CLASSICAL_FIRST = "classical-first"
    MIN_ESTIMATED_LATENCY = "min-estimated-latency"
    MIN_COST_UNDER_QUALITY = "min-cost-under-quality-constraint"
    FALLBACK_SAFE = "fallback-safe"


@dataclass(slots=True)
class QueryRequest:
    query_id: str
    source: str
    rows: list[dict[str, Any]]
    filters: list[dict[str, Any]] = field(default_factory=list)
    group_by: list[str] = field(default_factory=list)
    aggregate: dict[str, Any] = field(default_factory=lambda: {"type": "count"})
    quality_budget: dict[str, float] = field(default_factory=lambda: {"max_error": 0.05, "min_confidence": 0.95, "min_success_probability": 0.8})
    resource_budget: dict[str, float] = field(default_factory=lambda: {"max_depth": 500, "max_qubits": 32, "max_shots": 10000, "max_latency_ms": 5000, "max_two_qubit_gates": 10000})
    data_version: str = "v1"
    encoding_version: str = "native-v1"
    circuit_version: str = "qute-v1"
    policy: ExecutionPolicy = ExecutionPolicy.C3_ADAPTIVE
    optimization_strategy: OptimizationStrategy = OptimizationStrategy.MIN_COST_UNDER_QUALITY
    shots: int = 1024
    random_seed: int = 7
    force_backend: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
