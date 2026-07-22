from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict
from typing import Iterable

from qute.api.contracts import BatchMetrics
from qute.api.query_result import QuantumResult, QuantumTask
from qute.quantum.backend.base import QuantumBackend


class BatchScheduler:
    """Groups tasks that can reuse the same state/circuit preparation."""

    def __init__(self, backend: QuantumBackend, *, max_batch_size: int = 16) -> None:
        self.backend = backend
        self.max_batch_size = max(1, max_batch_size)

    def compatibility_key(self, task: QuantumTask) -> str:
        payload = task.payload
        key = {
            "state_ref": payload.get("state_ref"),
            "probabilities": payload.get("probabilities"),
            "circuit_skeleton": payload.get("circuit_skeleton", payload.get("circuit_ir")),
            "backend": self.backend.metadata().name,
            "shots": task.shots,
        }
        return json.dumps(key, sort_keys=True, separators=(",", ":"), default=str)

    def group(self, tasks: Iterable[QuantumTask]) -> list[list[QuantumTask]]:
        groups: dict[str, list[QuantumTask]] = {}
        for task in tasks:
            key = self.compatibility_key(task)
            bucket = groups.setdefault(key, [])
            if len(bucket) >= self.max_batch_size:
                key = f"{key}#{len(bucket) // self.max_batch_size}"
                bucket = groups.setdefault(key, [])
            bucket.append(task)
        return list(groups.values())

    def execute(self, tasks: Iterable[QuantumTask], *, queued_at: float | None = None) -> list[tuple[list[QuantumResult], BatchMetrics]]:
        submitted = list(tasks)
        wait_ms = max(0.0, (time.perf_counter() - queued_at) * 1000) if queued_at is not None else 0.0
        output: list[tuple[list[QuantumResult], BatchMetrics]] = []
        for group in self.group(submitted):
            started = time.perf_counter()
            results = self.backend.execute_batch(group)
            execution_ms = (time.perf_counter() - started) * 1000
            shared_compile = results[0].timings_ms.get("compile", 0.0)
            shared_prepare = results[0].timings_ms.get("prepare", 0.0)
            metrics = BatchMetrics(
                batch_id=str(uuid.uuid4()), batch_size=len(group), batch_wait_time_ms=wait_ms,
                batch_execution_time_ms=execution_ms,
                amortized_compile_time_ms=shared_compile / len(group),
                amortized_prepare_time_ms=shared_prepare / len(group),
                compatibility_key=self.compatibility_key(group[0]),
            )
            output.append((results, metrics))
        return output


def metrics_to_dict(metrics: BatchMetrics) -> dict[str, object]:
    return asdict(metrics)
