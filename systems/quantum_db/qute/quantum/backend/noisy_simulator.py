from __future__ import annotations

from dataclasses import replace

from qute.api.query_result import QuantumResult, QuantumTask
from qute.quantum.measurement import normalize_probabilities
from qute.quantum.resource_estimator import estimate_task_resources

from .base import BackendMetadata
from .ideal_simulator import IdealSimulatorBackend


class NoisySimulatorBackend(IdealSimulatorBackend):
    def __init__(self, *, depolarizing_probability: float = 0.02, max_qubits: int = 32,
                 max_depth: int = 500, available: bool = True) -> None:
        super().__init__(max_qubits=max_qubits, max_depth=max_depth)
        self.depolarizing_probability = min(1.0, max(0.0, depolarizing_probability))
        self.available = available
        self._metadata = BackendMetadata("noisy_simulator", "simulator", "1", available, max_qubits, max_depth,
                                         f"depolarizing({self.depolarizing_probability})")

    def estimate(self, task: QuantumTask):
        return estimate_task_resources(task, max_qubits=self._metadata.max_qubits, max_depth=self._metadata.max_depth,
                                       noise_factor=self.depolarizing_probability, available=self.available)

    def execute(self, task: QuantumTask) -> QuantumResult:
        source = task.payload.get("_prepared_probabilities", task.payload.get("probabilities", {"0": 0.5, "1": 0.5}))
        raw = normalize_probabilities(source)
        uniform = 1.0 / len(raw)
        payload = dict(task.payload)
        payload["probabilities"] = {key: (1 - self.depolarizing_probability) * value + self.depolarizing_probability * uniform for key, value in raw.items()}
        if "_prepared_probabilities" in payload:
            payload["_prepared_probabilities"] = payload["probabilities"]
        result = super().execute(replace(task, payload=payload))
        result.backend = self._metadata.name
        result.quality.estimated_fidelity = max(0.0, 1.0 - self.depolarizing_probability * result.resources.circuit_depth)
        result.quality.success_probability = result.quality.estimated_fidelity
        result.metadata["noise_model"] = self._metadata.noise_model
        return result
