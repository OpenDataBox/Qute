from __future__ import annotations

import time

from data_plane.quantum.backend import BackendConfig
from data_plane.quantum.executor import QuantumExecutor
from qute.api.contracts import QualityContract
from qute.api.query_result import QuantumResult, QuantumTask
from qute.quantum.resource_estimator import estimate_task_resources

from .base import BackendMetadata, BackendUnavailable, QuantumBackend


class OriginQBackend(QuantumBackend):
    def __init__(self, config: BackendConfig) -> None:
        self.config = config
        self.executor = QuantumExecutor(backend_config=config)

    def metadata(self) -> BackendMetadata:
        available = bool(self.config.api_token or self.config.api_base)
        return BackendMetadata(self.config.qcloud_backend_name or self.config.backend_name, "qpu", "pyqpanda3",
                               available, self.config.num_qubits, 500, "device")

    def estimate(self, task: QuantumTask):
        meta = self.metadata()
        return estimate_task_resources(task, max_qubits=meta.max_qubits, max_depth=meta.max_depth, available=meta.available)

    def execute(self, task: QuantumTask) -> QuantumResult:
        ir = task.payload.get("circuit_ir")
        if not isinstance(ir, dict):
            raise ValueError("OriginQ task requires circuit_ir")
        if not self.metadata().available:
            raise BackendUnavailable("OriginQ credentials or endpoint are unavailable")
        resources = self.estimate(task)
        start = time.perf_counter()
        compiled = self.executor.execute({"action": "compile", "payload": {"ir": ir}})["result"]
        compile_ms = (time.perf_counter() - start) * 1000
        result = self.executor.execute({"action": "run", "payload": {"compiled": compiled, "shots": task.shots}})["result"]
        quality = QualityContract(estimated_error=None, confidence_interval=None, confidence_level=None, estimated_fidelity=None,
                                  success_probability=None, shots=task.shots,
                                  error_budget=float(task.quality_budget.get("max_error", 0.05)),
                                  confidence_threshold=float(task.quality_budget.get("min_confidence", 0.95)),
                                  success_threshold=float(task.quality_budget.get("min_success_probability", 0.8)))
        return QuantumResult(task.task_id, self.metadata().name, None, result.counts, quality, resources,
                             {"compile": compile_ms, "execute": result.latency_ms}, metadata=dict(result.metadata))
