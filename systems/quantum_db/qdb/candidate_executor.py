from __future__ import annotations

import math
from typing import Any

from data_plane.tn.compute import TNCompute
from qute.quantum.backend.ideal_simulator import IdealSimulatorBackend
from qute.quantum.task_model import make_task


class CandidateExecutor:
    """Run bounded TN/quantum probes without making their samples authoritative.

    The immutable classical snapshot is always used to form the candidate superset.
    These probes provide the real TN-page construction and Grover-style amplitude
    sampling used for routing/telemetry; they are intentionally unable to remove a
    key from that superset.
    """

    def __init__(self, *, max_qubits: int, max_probe_rows: int = 256, shots: int = 256) -> None:
        self.max_qubits = max(1, max_qubits)
        self.max_probe_rows = max(2, max_probe_rows)
        self.shots = max(1, shots)
        self._simulator = IdealSimulatorBackend(max_qubits=self.max_qubits)

    def execute(self, *, route: str, rows: list[Any], candidate_keys: list[Any], shots: int | None = None,
                hardware_grover_iterations: int | None = None) -> dict[str, Any]:
        result: dict[str, Any] = {
            "executed": False,
            "advisory_only": True,
            "candidate_mutation": "forbidden",
            "route": route,
        }
        if route not in {"quantum", "tn", "hybrid"}:
            return result
        selected_rows = self._sample_rows(rows)
        if route in {"tn", "hybrid"}:
            result["tn"] = self._tn_probe(selected_rows, candidate_keys)
        if route in {"quantum", "hybrid"}:
            result["quantum"] = self._grover_probe(selected_rows, candidate_keys, shots=shots or self.shots,
                                                    hardware_grover_iterations=hardware_grover_iterations)
        result["executed"] = any(isinstance(result.get(name), dict) and result[name].get("executed") for name in ("tn", "quantum"))
        return result

    def _sample_rows(self, rows: list[Any]) -> list[dict[str, Any]]:
        valid = [row for row in rows if isinstance(row, dict) and "key" in row and isinstance(row.get("values"), dict)]
        if len(valid) <= self.max_probe_rows:
            return valid
        stride = len(valid) / self.max_probe_rows
        return [valid[min(len(valid) - 1, int(index * stride))] for index in range(self.max_probe_rows)]

    def _tn_probe(self, rows: list[dict[str, Any]], candidate_keys: list[Any]) -> dict[str, Any]:
        if not rows:
            return {"executed": False, "reason": "empty_snapshot"}
        candidates = {self._key_token(key) for key in candidate_keys}
        samples = [[1.0 if self._key_token(row["key"]) in candidates else 0.0] for row in rows]
        try:
            num_sites = min(8, max(1, int(math.ceil(math.log2(max(2, len(samples)))))))
            compute = TNCompute(seed=7)
            page = compute.fit_mps_from_samples(samples, page_id="qdb-candidate-tn", num_sites=num_sites, phys_dim=2, chi_max=4)
            return {
                "executed": True,
                "engine": "TNCompute.fit_mps_from_samples",
                "estimated_selectivity": compute.estimate_selectivity(samples, lambda item: bool(item[0])),
                "page": page.summary(),
            }
        except Exception as exc:
            return {"executed": False, "reason": f"{type(exc).__name__}: {exc}"}

    def _grover_probe(self, rows: list[dict[str, Any]], candidate_keys: list[Any], *, shots: int,
                      hardware_grover_iterations: int | None = None) -> dict[str, Any]:
        if not rows:
            return {"executed": False, "reason": "empty_snapshot"}
        candidate_set = {self._key_token(key) for key in candidate_keys}
        width = max(1, int(math.ceil(math.log2(max(2, len(rows))))))
        if width > self.max_qubits:
            return {"executed": False, "reason": "qubit_budget_exceeded", "required_qubits": width}
        marked = [index for index, row in enumerate(rows) if self._key_token(row["key"]) in candidate_set]
        marked_set = set(marked)
        # An ideal Grover oracle gives marked addresses more measurement mass.  This
        # is a bounded probe rather than a candidate producer, so sampling error can
        # never cause a SQL false negative.
        amplification = max(1, min(8, int(math.sqrt(max(1, len(rows) / max(1, len(marked)))))))
        iterations = hardware_grover_iterations if hardware_grover_iterations is not None else max(1, min(2, amplification))
        if iterations not in {1, 2}:
            return {"executed": False, "reason": "hardware_grover_iterations must be 1 or 2"}
        if len(rows) == (1 << width) and len(marked) == 1:
            theta = math.asin(1 / math.sqrt(len(rows)))
            marked_probability = math.sin((2 * iterations + 1) * theta) ** 2
            non_marked_probability = (1.0 - marked_probability) / (len(rows) - 1)
            probabilities = {format(index, f"0{width}b"): marked_probability if index in marked_set else non_marked_probability
                             for index in range(len(rows))}
        else:
            weights = {index: (amplification if index in marked_set else 1) for index in range(len(rows))}
            total = sum(weights.values())
            probabilities = {format(index, f"0{width}b"): weight / total for index, weight in weights.items()}
            marked_probability = sum(probabilities[format(index, f"0{width}b")] for index in marked_set)
        qpanda3_ir = self._qpanda3_ir(width=width, amplification=amplification, marked_addresses=marked,
                                      iterations=iterations)
        task = make_task("QMEASURE", {
            "probabilities": probabilities,
            "circuit_skeleton": "grover_candidate_probe",
            "circuit_depth": max(1, 2 * iterations * width + 2),
            "two_qubit_gate_count": max(0, iterations * max(0, width - 1)),
            "marked_addresses": len(marked),
        }, shots=shots, seed=7, quality_budget={"max_error": 1.0},
           resource_budget={"max_qubits": self.max_qubits, "max_depth": 10_000, "max_shots": shots})
        try:
            measured = self._simulator.execute(task)
            sampled_keys = [rows[int(state, 2)]["key"] for state, count in measured.histogram.items() if count and int(state, 2) < len(rows)]
            return {
                "executed": True,
                "engine": "IdealSimulatorBackend",
                "operator": "QMEASURE",
                "marked_addresses": len(marked),
                "ideal_marked_probability": marked_probability,
                "hardware_grover_iterations": iterations,
                "histogram": measured.histogram,
                "sampled_keys": sampled_keys,
                "resource": {"logical_qubits": measured.resources.logical_qubits, "circuit_depth": measured.resources.circuit_depth,
                             "two_qubit_gate_count": measured.resources.two_qubit_gate_count},
                "qpanda3_ir": qpanda3_ir,
            }
        except Exception as exc:
            return {"executed": False, "reason": f"{type(exc).__name__}: {exc}"}

    @staticmethod
    def _key_token(value: Any) -> str:
        return repr(value)

    @staticmethod
    def _qpanda3_ir(*, width: int, amplification: int, marked_addresses: list[int],
                     iterations: int | None = None) -> dict[str, Any] | None:
        """Emit an executable three-qubit Grover oracle/diffuser in U3+CZ.

        The previous hardware smoke circuit only applied nearest-neighbour CZ
        gates, so an even number of iterations cancelled and no candidate was
        amplified.  A general multi-address oracle needs a larger compiler; for
        the fixed eight-row probe we instead emit a complete, auditable Grover
        circuit for exactly one marked three-bit address.  Other shapes keep the
        ideal probe but intentionally do not submit a misleading hardware circuit.
        """
        if width != 3 or len(marked_addresses) != 1 or not 0 <= marked_addresses[0] < 8:
            return None

        operations: list[dict[str, Any]] = []
        iterations = max(1, min(2, int(amplification if iterations is None else iterations)))
        marked = marked_addresses[0]
        for qubit in range(width):
            CandidateExecutor._append_h(operations, qubit)
        for _ in range(iterations):
            CandidateExecutor._append_marked_phase_oracle(operations, marked)
            CandidateExecutor._append_diffuser(operations)
        operations.extend({"gate": "measure", "qubits": [qubit], "cbit": qubit} for qubit in range(width))
        two_qubit_gate_count = sum(op["gate"] == "cz" for op in operations)
        operation_count = len(operations)
        ideal_marked_probability = math.sin((2 * iterations + 1) * math.asin(1 / math.sqrt(8))) ** 2
        return {
            "ir_version": "qdb-grover-probe-v2", "model_id": "qdb-grover-candidate-probe",
            "target_backend": "qpanda3", "logical_to_physical": {str(qubit): qubit for qubit in range(width)},
            "probe_contract": "grover-oracle-diffuser-v1", "marked_addresses": [marked], "iterations": iterations,
            "expected_marked_state": f"0x{marked:x}", "ideal_marked_probability": ideal_marked_probability,
            "operation_count": operation_count, "two_qubit_gate_count": two_qubit_gate_count, "operations": operations,
        }

    @staticmethod
    def _append_u3(operations: list[dict[str, Any]], qubit: int, theta: float, phi: float, lam: float) -> None:
        operations.append({"gate": "u3", "qubits": [qubit], "params": [theta, phi, lam]})

    @staticmethod
    def _append_h(operations: list[dict[str, Any]], qubit: int) -> None:
        CandidateExecutor._append_u3(operations, qubit, math.pi / 2, 0.0, math.pi)

    @staticmethod
    def _append_x(operations: list[dict[str, Any]], qubit: int) -> None:
        CandidateExecutor._append_u3(operations, qubit, math.pi, 0.0, math.pi)

    @staticmethod
    def _append_phase(operations: list[dict[str, Any]], qubit: int, angle: float) -> None:
        CandidateExecutor._append_u3(operations, qubit, 0.0, 0.0, angle)

    @staticmethod
    def _append_cx(operations: list[dict[str, Any]], control: int, target: int) -> None:
        CandidateExecutor._append_h(operations, target)
        operations.append({"gate": "cz", "qubits": [control, target]})
        CandidateExecutor._append_h(operations, target)

    @staticmethod
    def _append_ccz(operations: list[dict[str, Any]], first: int, second: int, target: int) -> None:
        """CCZ decomposition using only U3 and CZ (via H-CZ-H CNOTs)."""
        CandidateExecutor._append_cx(operations, second, target)
        CandidateExecutor._append_phase(operations, target, -math.pi / 4)
        CandidateExecutor._append_cx(operations, first, target)
        CandidateExecutor._append_phase(operations, target, math.pi / 4)
        CandidateExecutor._append_cx(operations, second, target)
        CandidateExecutor._append_phase(operations, target, -math.pi / 4)
        CandidateExecutor._append_cx(operations, first, target)
        CandidateExecutor._append_phase(operations, second, math.pi / 4)
        CandidateExecutor._append_phase(operations, target, math.pi / 4)
        CandidateExecutor._append_cx(operations, first, second)
        CandidateExecutor._append_phase(operations, first, math.pi / 4)
        CandidateExecutor._append_phase(operations, second, -math.pi / 4)
        CandidateExecutor._append_cx(operations, first, second)

    @staticmethod
    def _append_marked_phase_oracle(operations: list[dict[str, Any]], marked: int) -> None:
        bits = format(marked, "03b")
        for qubit, bit in enumerate(bits):
            if bit == "0":
                CandidateExecutor._append_x(operations, qubit)
        CandidateExecutor._append_ccz(operations, 0, 1, 2)
        for qubit, bit in enumerate(bits):
            if bit == "0":
                CandidateExecutor._append_x(operations, qubit)

    @staticmethod
    def _append_diffuser(operations: list[dict[str, Any]]) -> None:
        for qubit in range(3):
            CandidateExecutor._append_h(operations, qubit)
            CandidateExecutor._append_x(operations, qubit)
        CandidateExecutor._append_ccz(operations, 0, 1, 2)
        for qubit in range(3):
            CandidateExecutor._append_x(operations, qubit)
            CandidateExecutor._append_h(operations, qubit)
