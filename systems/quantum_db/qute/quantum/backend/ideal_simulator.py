from __future__ import annotations

import math
import time
from dataclasses import replace
from typing import Any

from qute.api.contracts import QualityContract
from qute.api.query_result import QuantumResult, QuantumTask
from qute.quantum.measurement import normalize_probabilities, sample_histogram
from qute.quantum.resource_estimator import estimate_task_resources

from .base import BackendMetadata, QuantumBackend


class IdealSimulatorBackend(QuantumBackend):
    def __init__(self, *, max_qubits: int = 32, max_depth: int = 10_000) -> None:
        self._metadata = BackendMetadata("ideal_simulator", "simulator", "1", True, max_qubits, max_depth)

    def metadata(self) -> BackendMetadata:
        return self._metadata

    def estimate(self, task: QuantumTask):
        return estimate_task_resources(task, max_qubits=self._metadata.max_qubits, max_depth=self._metadata.max_depth)

    def execute(self, task: QuantumTask) -> QuantumResult:
        resources = self.estimate(task)
        if not resources.backend_feasible:
            raise ValueError("; ".join(resources.feasibility_reasons))
        if task.payload.get("_reuse_compiled"):
            compile_ms = 0.0
        else:
            compile_start = time.perf_counter()
            hash((task.operator, tuple(sorted(task.payload.keys()))))
            compile_ms = (time.perf_counter() - compile_start) * 1000
        prepared = task.payload.get("_prepared_probabilities")
        if isinstance(prepared, dict):
            probabilities, prepare_ms = dict(prepared), 0.0
        else:
            prepare_start = time.perf_counter()
            probabilities = normalize_probabilities(task.payload.get("probabilities", {"0": 0.5, "1": 0.5}))
            prepare_ms = (time.perf_counter() - prepare_start) * 1000
        execute_start = time.perf_counter()
        histogram = sample_histogram(probabilities, task.shots, task.seed)
        execute_ms = (time.perf_counter() - execute_start) * 1000
        value, variance = self._operator_value(task, histogram)
        absolute_error = 1.96 * math.sqrt(max(0.0, variance) / task.shots)
        error = absolute_error / max(1e-12, abs(float(value))) if isinstance(value, (int, float)) else None
        quality = QualityContract(
            estimated_error=error, confidence_interval=(float(value) - absolute_error, float(value) + absolute_error) if isinstance(value, (int, float)) else None,
            confidence_level=0.95,
            estimated_fidelity=1.0, success_probability=1.0, shots=task.shots,
            error_budget=float(task.quality_budget.get("max_error", 0.05)),
            confidence_threshold=float(task.quality_budget.get("min_confidence", 0.95)),
            success_threshold=float(task.quality_budget.get("min_success_probability", 0.8)),
        )
        return QuantumResult(task.task_id, self._metadata.name, value, histogram, quality, resources,
                             {"prepare": prepare_ms, "compile": compile_ms, "execute": execute_ms, "measure": 0.0, "postprocess": 0.0})

    def execute_batch(self, tasks: list[QuantumTask]) -> list[QuantumResult]:
        if not tasks:
            return []
        prepare_start = time.perf_counter()
        prepared = normalize_probabilities(tasks[0].payload.get("probabilities", {"0": 0.5, "1": 0.5}))
        shared_prepare_ms = (time.perf_counter() - prepare_start) * 1000
        results: list[QuantumResult] = []
        for index, task in enumerate(tasks):
            payload = dict(task.payload) | {"_prepared_probabilities": prepared, "_reuse_compiled": index > 0}
            result = self.execute(replace(task, payload=payload))
            if index == 0:
                result.timings_ms["prepare"] = shared_prepare_ms
            results.append(result)
        return results

    @staticmethod
    def _operator_value(task: QuantumTask, histogram: dict[str, int]) -> tuple[Any, float]:
        shots = max(1, sum(histogram.values()))
        if task.operator == "QMEASURE":
            return {key: count / shots for key, count in histogram.items()}, 0.0
        if task.operator == "QSIMILARITY":
            left, right = task.payload.get("left", []), task.payload.get("right", [])
            dot = sum(float(a) * float(b) for a, b in zip(left, right))
            nl = math.sqrt(sum(float(v) ** 2 for v in left))
            nr = math.sqrt(sum(float(v) ** 2 for v in right))
            similarity = 0.0 if not nl or not nr else (dot / (nl * nr)) ** 2
            return similarity, similarity * (1 - similarity)
        state_values = {str(k): float(v) for k, v in task.payload.get("state_values", {}).items()}
        samples = [state_values.get(state, float(int(state, 2) if set(state) <= {"0", "1"} else 0)) for state, count in histogram.items() for _ in range(count)]
        mean = sum(samples) / shots
        variance = sum((value - mean) ** 2 for value in samples) / shots
        scale = float(task.payload.get("result_scale", 1.0))
        return mean * scale, variance * scale * scale
