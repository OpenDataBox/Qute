from __future__ import annotations

from typing import Any

from data_plane.tn.exproter import TNExporter
from data_plane.tn.page import TNPage
from qute.api.query_result import QuantumTask
from qute.quantum.task_model import make_task


class TNPageTaskAdapter:
    """Converts a versioned TN-Page into a backend-neutral QuantumTask."""

    def __init__(self, exporter: TNExporter | None = None) -> None:
        self.exporter = exporter or TNExporter()

    def to_task(self, page: TNPage, *, data_version: str, target_backend: str, operator: str,
                observable: str, shots: int, seed: int, quality_budget: dict[str, float],
                resource_budget: dict[str, float], probabilities: dict[str, float] | None = None,
                state_values: dict[str, float] | None = None) -> QuantumTask:
        page.validate()
        if page.metadata.version != data_version:
            raise ValueError(f"TN-Page version {page.metadata.version!r} does not match data version {data_version!r}")
        packet = self.exporter.export(page, target_backend=target_backend)
        circuit_ir = self.exporter.to_quantum_ir(packet)
        operations = circuit_ir.get("operations", [])
        payload: dict[str, Any] = {
            "state_ref": page.page_id,
            "circuit_skeleton": f"tn:{page.metadata.layout}:{page.metadata.encoding}",
            "circuit_ir": circuit_ir,
            "circuit_depth": len(operations),
            "two_qubit_gate_count": sum(1 for op in operations if str(op.get("gate", "")).lower() in {"cx", "cz", "swap"}),
            "tn_page_summary": page.summary(),
            "data_version": data_version,
            "observable": observable,
        }
        if probabilities is not None:
            payload["probabilities"] = dict(probabilities)
        if state_values is not None:
            payload["state_values"] = dict(state_values)
        return make_task(operator, payload, shots=shots, seed=seed,
                         quality_budget=quality_budget, resource_budget=resource_budget)
