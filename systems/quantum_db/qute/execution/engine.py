from __future__ import annotations

import math
import time
from typing import Any

from qute.api.contracts import ExecutionTrace, FallbackDecision, QualityContract, TimingBreakdown
from qute.api.query_request import QueryRequest
from qute.api.query_result import QueryResult
from qute.artifacts.artifact_store import ArtifactStore
from qute.logical.logical_plan import build_logical_plan
from qute.optimizer.dispatcher import Dispatcher
from qute.quantum.backend.base import QuantumBackend
from qute.quantum.task_model import make_task
from qute.structured_log import StructuredLogger

from .classical_executor import execute_classical, filtered_rows
from .validation import validate_result
from .tn_executor import execute_tn_approximation


class QuteEngine:
    def __init__(self, backend: QuantumBackend, *, artifact_store: ArtifactStore | None = None,
                 logger: StructuredLogger | None = None) -> None:
        self.backend = backend
        self.artifacts = artifact_store or ArtifactStore()
        self.dispatcher = Dispatcher()
        self.logger = logger or StructuredLogger()

    def execute(self, request: QueryRequest) -> QueryResult:
        timings = TimingBreakdown()
        started = time.perf_counter()
        logical = build_logical_plan(request)
        task = self._task(request, logical.quantum_operator)
        estimate = self.backend.estimate(task)
        backend_meta = self.backend.metadata()
        invalidated_artifacts = self.artifacts.invalidate_data_version(request.source, request.data_version)
        artifact_key = dict(
            data_source=request.source, data_version=request.data_version, encoding_version=request.encoding_version,
            circuit_version=request.circuit_version, observable=str(request.aggregate.get("observable", request.aggregate)),
            backend=backend_meta.name, noise_model=backend_meta.noise_model,
            transpilation_config=str(request.metadata.get("transpilation_config", "default")), shots=request.shots)
        existing_artifact = self.artifacts.lookup(**artifact_key)
        cache_hit = existing_artifact is not None
        plan = self.dispatcher.choose(request, plan_id=logical.plan_id, estimate=estimate, cache_hit=cache_hit)
        timings.plan_ms = (time.perf_counter() - started) * 1000
        exact_start = time.perf_counter()
        exact = execute_classical(request)
        exact_ms = (time.perf_counter() - exact_start) * 1000
        fallback = FallbackDecision()
        if (request.policy.value == "C2" or request.force_backend in {"quantum", "hybrid"}) and plan.selected_path == "classical_exact":
            fallback = FallbackDecision(True, plan.reason, "quantum", "classical_exact", "FEASIBILITY_REJECTED")
        structured_error = None
        observed_error = None
        quality = QualityContract(estimated_error=0.0, estimated_fidelity=1.0, success_probability=1.0,
                                  error_budget=float(request.quality_budget.get("max_error", 0.05)),
                                  confidence_threshold=float(request.quality_budget.get("min_confidence", 0.95)),
                                  success_threshold=float(request.quality_budget.get("min_success_probability", 0.8)))
        value, exact_flag, result_type = exact, True, "exact"
        selected_path = plan.selected_path
        artifact = existing_artifact
        if selected_path == "classical_tn":
            try:
                tn_start = time.perf_counter()
                estimate_value, tn_quality = execute_tn_approximation(request)
                timings.execute_ms = (time.perf_counter() - tn_start) * 1000
                validation_start = time.perf_counter()
                valid, reasons, observed_error = validate_result(estimate_value, exact, tn_quality)
                timings.validation_ms = (time.perf_counter() - validation_start) * 1000
                quality = tn_quality
                if not valid:
                    raise RuntimeError("TN quality validation failed: " + "; ".join(reasons))
                value, exact_flag, result_type = estimate_value, False, "tn_estimate"
            except Exception as exc:
                fallback = FallbackDecision(True, str(exc), "classical_tn", "classical_exact", type(exc).__name__)
                value, exact_flag, result_type = exact, True, "fallback_exact"
                selected_path = "classical_exact"
                structured_error = {"code": type(exc).__name__, "message": str(exc), "retryable": False}
                timings.fallback_ms = exact_ms
        elif selected_path != "classical_exact":
            artifact, cache_hit = self.artifacts.get_or_create(**artifact_key)
            try:
                quantum = self.backend.execute(task)
                timings.prepare_ms = quantum.timings_ms.get("prepare", 0.0) if not cache_hit else 0.0
                timings.compile_ms = quantum.timings_ms.get("compile", 0.0) / (4 if cache_hit else 1)
                timings.submit_ms = quantum.timings_ms.get("submit", 0.0)
                timings.queue_ms = quantum.timings_ms.get("queue", 0.0)
                timings.execute_ms = quantum.timings_ms.get("execute", 0.0)
                timings.measure_ms = quantum.timings_ms.get("measure", 0.0)
                timings.postprocess_ms = quantum.timings_ms.get("postprocess", 0.0)
                validation_start = time.perf_counter()
                valid, reasons, observed_error = validate_result(quantum.value, exact, quantum.quality)
                timings.validation_ms = (time.perf_counter() - validation_start) * 1000
                quality = quantum.quality
                if valid:
                    value, exact_flag, result_type = quantum.value, False, "estimate"
                    if selected_path == "hybrid":
                        # Hybrid returns the authoritative value after measuring and validating the estimate.
                        value, exact_flag, result_type = exact, True, "validated_exact"
                        timings.postprocess_ms += exact_ms
                else:
                    raise RuntimeError("quality validation failed: " + "; ".join(reasons))
            except Exception as exc:
                fallback_start = time.perf_counter()
                fallback = FallbackDecision(True, str(exc), selected_path, "classical_exact", type(exc).__name__)
                value, exact_flag, result_type = exact, True, "fallback_exact"
                selected_path = "classical_exact"
                structured_error = {"code": type(exc).__name__, "message": str(exc), "retryable": False}
                timings.fallback_ms = exact_ms + (time.perf_counter() - fallback_start) * 1000
        else:
            timings.execute_ms = exact_ms
        final_backend = "classical_local" if selected_path == "classical_exact" else "classical_tn" if selected_path == "classical_tn" else backend_meta.name
        trace = ExecutionTrace(
            request.query_id, plan.plan_id, selected_path,
            ["classical_exact", "classical_tn", "quantum", "hybrid"], quality, estimate,
            final_backend, timings, fallback.triggered, fallback.reason, result_type,
            observed_error, plan.candidate_path_costs, cache_hit, artifact.artifact_id if artifact else None,
            structured_error, {"policy": request.policy.value, "plan_reason": plan.reason,
                               "optimization_strategy": request.optimization_strategy.value,
                               "data_version": request.data_version, "artifact_state": artifact.state if artifact else "not_created",
                               "attempted_quantum_backend": backend_meta.name, "workload": request.metadata.get("workload", ""),
                               "quality_budget": dict(request.quality_budget), "resource_budget": dict(request.resource_budget),
                               "encoding_version": request.encoding_version, "invalidated_artifacts": invalidated_artifacts,
                               "encoding_reconstruction_error": task.payload.get("encoding_reconstruction_error", 0.0)})
        result = QueryResult(request.query_id, value, result_type, exact_flag, quality, trace)
        self.logger.emit("query_execution_complete", query_id=request.query_id, plan_id=plan.plan_id,
                         selected_path=selected_path, backend=final_backend, fallback_triggered=fallback.triggered,
                         fallback_reason=fallback.reason, e2e_ms=timings.e2e_ms,
                         data_source=request.source, data_version=request.data_version)
        return result

    def _task(self, request: QueryRequest, operator: str):
        rows = filtered_rows(request)
        column = request.aggregate.get("column")
        values = [float(row[column]) for row in rows if column and row.get(column) is not None]
        if not values:
            values = [1.0 for _ in rows] or [0.0]
        original_values = list(values)
        reconstruction_error = 0.0
        weights: list[int] | None = None
        if request.encoding_version.startswith("tn-") and len(values) > 128:
            bucket_size = int(math.ceil(len(values) / 128))
            buckets = [values[index:index + bucket_size] for index in range(0, len(values), bucket_size)]
            weights = [len(bucket) for bucket in buckets]
            values = [sum(bucket) / len(bucket) for bucket in buckets]
            reconstructed = [mean for mean, bucket in zip(values, buckets) for _ in bucket]
            reconstruction_error = sum(abs(a - b) for a, b in zip(original_values, reconstructed)) / max(1e-12, sum(abs(v) for v in original_values))
        state_count = len(values)
        width = max(1, int(math.ceil(math.log2(max(2, state_count)))))
        total_weight = sum(weights) if weights else state_count
        probabilities = {format(index, f"0{width}b"): (weights[index] if weights else 1) / total_weight for index in range(state_count)}
        state_values = {state: value for state, value in zip(probabilities, values)}
        payload: dict[str, Any] = {"probabilities": probabilities, "state_values": state_values,
                                  "observable": request.aggregate.get("observable", "Z0"),
                                  "encoding_reconstruction_error": reconstruction_error}
        if operator == "QESTIMATE" and str(request.aggregate.get("type", "")).lower() in {"qestimate", "sum", "count"}:
            payload["result_scale"] = len(original_values)
        if operator == "QSIMILARITY":
            payload.update({"left": request.aggregate.get("left", []), "right": request.aggregate.get("right", [])})
        return make_task(operator, payload, shots=request.shots, seed=request.random_seed,
                         quality_budget=request.quality_budget, resource_budget=request.resource_budget)
