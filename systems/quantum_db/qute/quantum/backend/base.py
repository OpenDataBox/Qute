from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from qute.api.contracts import ResourceEstimate
from qute.api.query_result import QuantumResult, QuantumTask


class BackendUnavailable(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class BackendMetadata:
    name: str
    kind: str
    version: str
    available: bool
    max_qubits: int
    max_depth: int
    noise_model: str = "none"


class QuantumBackend(ABC):
    @abstractmethod
    def metadata(self) -> BackendMetadata: ...

    @abstractmethod
    def estimate(self, task: QuantumTask) -> ResourceEstimate: ...

    @abstractmethod
    def execute(self, task: QuantumTask) -> QuantumResult: ...

    def execute_batch(self, tasks: list[QuantumTask]) -> list[QuantumResult]:
        return [self.execute(task) for task in tasks]
