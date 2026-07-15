from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from data_plane.config_loader import load_runtime_config
from data_plane.quantum.backend import BackendConfig
from data_plane.quantum.executor import QuantumExecutor
from data_plane.tn.exproter import TNExporter
from data_plane.tn.workloads import TNWorkloadService, WorkloadConfig


@dataclass
class TNBuildRequest:
    dataset: str
    samples: list[list[float]]
    tn_mode: str
    shots: int | None = None


class CdkTNQuantumService:
    """API-style facade for TN build -> cloud quantum service execution."""

    def __init__(self, *, config_path: str | None = None) -> None:
        self.runtime = load_runtime_config(config_path)
        qcfg = dict(self.runtime.get("quantum", {}))
        hwcfg = self._load_hardware_profile(qcfg.get("hardware_profile"))
        raw_api_base = str(qcfg.get("api_base", "")).strip()
        parsed_api_base = urlparse(raw_api_base)
        api_base_is_url = bool(parsed_api_base.scheme and parsed_api_base.hostname)
        api_token = str(qcfg.get("api_token", hwcfg.get("API_KEY", ""))).strip()
        if raw_api_base and not api_base_is_url and not api_token:
            api_token = raw_api_base
            raw_api_base = ""
        qcloud_backend = str(qcfg.get("qcloud_backend_name", "")).strip()
        if not qcloud_backend:
            chip_name = str(qcfg.get("chip_name", hwcfg.get("chip_name", ""))).lower()
            qcloud_backend = "WK_C180" if "wukong" in chip_name else "full_amplitude"
        backend = BackendConfig(
            backend_name=str(qcfg.get("backend_name", "qpanda3-sim")),
            api_base=raw_api_base if api_base_is_url else "",
            api_token=api_token,
            qcloud_backend_name=qcloud_backend,
            enforce_https=bool(qcfg.get("enforce_https", True)),
            allowed_hosts=list(qcfg.get("allowed_hosts", [])),
            timeout_sec=int(qcfg.get("timeout_sec", 20)),
            allow_local_fallback=bool(qcfg.get("allow_local_fallback", True)),
            no_fallback_actions=tuple(qcfg.get("no_fallback_actions", ("compile", "run"))),
            num_qubits=int(qcfg.get("num_qubits", hwcfg.get("num_qubits", 16))),
            num_couplers=int(qcfg.get("num_couplers", hwcfg.get("num_couplers", 0))),
            coupling_map=[tuple(edge) for edge in qcfg.get("coupling_map", hwcfg.get("coupling_map", []))],
            basis_gates=list(qcfg.get("basis_gates", hwcfg.get("basis_gates", ["u3", "cz"]))),
            chip_name=str(qcfg.get("chip_name", hwcfg.get("chip_name", "default"))),
            calibration_epoch=str(qcfg.get("calibration_epoch", hwcfg.get("calibration_epoch", "default"))),
        )
        self.quantum = QuantumExecutor(backend_config=backend)
        self.exporter = TNExporter()

    def _load_hardware_profile(self, profile_path: Any) -> dict[str, Any]:
        if not profile_path:
            return {}
        raw = Path(str(profile_path)).read_text(encoding="utf-8")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise TypeError("hardware profile must be a JSON object")
        return payload

    def _workload_config(self, tn_mode: str) -> WorkloadConfig:
        return WorkloadConfig(
            num_sites=int(self.runtime["num_sites"]),
            phys_dim=int(self.runtime["phys_dim"]),
            chi_max=int(self.runtime["chi_max"]),
            keep_ratio=float(self.runtime["keep_ratio"]),
            tn_mode=tn_mode,
        )

    def _analyze_ir_cost(self, ir: dict[str, Any]) -> dict[str, Any]:
        ops = ir.get("operations", [])
        if not isinstance(ops, list):
            ops = []

        gate_counts: dict[str, int] = {}
        touched_qubits: set[int] = set()
        qubit_available_at: dict[int, int] = {}
        total_depth = 0
        prepare_depth = 0
        prepare_ops = 0

        for raw_op in ops:
            if not isinstance(raw_op, dict):
                continue
            gate = str(raw_op.get("gate", "")).strip().lower()
            if not gate:
                continue
            qubits = [int(q) for q in raw_op.get("qubits", [])]
            gate_counts[gate] = gate_counts.get(gate, 0) + 1
            touched_qubits.update(qubits)

            start_layer = max((qubit_available_at.get(q, 0) for q in qubits), default=0) + 1
            for q in qubits:
                qubit_available_at[q] = start_layer
            total_depth = max(total_depth, start_layer)

            if gate != "measure":
                prepare_ops += 1
                prepare_depth = max(prepare_depth, start_layer)

        two_qubit_gates = sum(gate_counts.get(g, 0) for g in ("cx", "cz", "swap"))
        one_qubit_gates = sum(count for gate, count in gate_counts.items() if gate not in {"cx", "cz", "swap", "measure"})
        return {
            "ir_num_qubits": (max(touched_qubits) + 1) if touched_qubits else 0,
            "qubit_load_info": dict(ir.get("qubit_load_info", {})),
            "ir_num_operations": sum(gate_counts.values()),
            "gate_counts": gate_counts,
            "one_qubit_gates": one_qubit_gates,
            "two_qubit_gates": two_qubit_gates,
            "measurement_ops": gate_counts.get("measure", 0),
            "gate_depth": total_depth,
            "prepare": {
                "num_operations": prepare_ops,
                "gate_counts": {k: v for k, v in gate_counts.items() if k != "measure"},
                "gate_depth": prepare_depth,
                "qubits": (max(touched_qubits) + 1) if touched_qubits else 0,
            },
        }

    def _estimate_hardware_cost(self, ir: dict[str, Any]) -> dict[str, Any]:
        backend = self.quantum.adapter.config
        coupling = [tuple(sorted((int(a), int(b)))) for a, b in backend.coupling_map]
        graph: dict[int, set[int]] = {i: set() for i in range(backend.num_qubits)}
        for a, b in coupling:
            graph.setdefault(a, set()).add(b)
            graph.setdefault(b, set()).add(a)

        ops = ir.get("operations", [])
        if not isinstance(ops, list):
            ops = []

        data_qubits = int(ir.get("qubit_load_info", {}).get("data_loading_qubits", 0))
        if str(ir.get("tn_mode", "")).lower() == "native_mapping":
            logical_to_physical = {q: q for q in range(min(data_qubits, backend.num_qubits))}
        else:
            logical_to_physical = self._build_topology_aware_layout(ir, graph, backend.num_qubits)
        if not logical_to_physical:
            logical_to_physical = {q: q for q in range(min(data_qubits, backend.num_qubits))}
        physical_qubits_used: set[int] = set(logical_to_physical.values())
        couplers_used: set[tuple[int, int]] = set()
        routed_ops: list[dict[str, Any]] = []
        route_failures: list[dict[str, Any]] = []
        original_two_qubit_ops = 0
        swap_count = 0

        for op in ops:
            if not isinstance(op, dict):
                continue
            gate = str(op.get("gate", "")).lower()
            qubits = op.get("qubits", [])
            if not isinstance(qubits, list):
                qubits = []

            if gate in {"cz", "cx", "swap"} and len(qubits) == 2:
                original_two_qubit_ops += 1
                p0 = logical_to_physical.get(int(qubits[0]), int(qubits[0]))
                p1 = logical_to_physical.get(int(qubits[1]), int(qubits[1]))
                path = self._shortest_path(graph, p0, p1)
                if not path:
                    route_failures.append({"gate": gate, "physical_qubits": [p0, p1]})
                    continue

                physical_qubits_used.update(path)
                for a, b in zip(path, path[1:]):
                    couplers_used.add(tuple(sorted((a, b))))

                if len(path) > 2:
                    # Move one endpoint along the shortest path until adjacent.
                    for a, b in zip(path[:-2], path[1:-1]):
                        routed_ops.append({"gate": "swap", "qubits": [a, b]})
                        swap_count += 1
                routed_ops.append({"gate": gate, "qubits": [path[-2], path[-1]]})
            else:
                physical = [logical_to_physical.get(int(q), int(q)) for q in qubits if isinstance(q, int)]
                physical_qubits_used.update(physical)
                routed_ops.append({"gate": gate, "qubits": physical})

        routed_depth = self._operation_depth(routed_ops)
        swap_cz_equivalent = 3 * swap_count if "cz" in set(backend.basis_gates) else swap_count
        return {
            "backend": backend.backend_name,
            "chip_name": backend.chip_name,
            "available_qubits": backend.num_qubits,
            "available_couplers": backend.num_couplers,
            "basis_gates": list(backend.basis_gates),
            "initial_layout": "topology_aware_roots",
            "logical_to_physical_size": len(logical_to_physical),
            "physical_qubits_used": len(physical_qubits_used),
            "couplers_used": len(couplers_used),
            "original_two_qubit_ops": original_two_qubit_ops,
            "routing_swap_count": swap_count,
            "routed_two_qubit_ops": original_two_qubit_ops + swap_count,
            "routed_cz_equivalent_ops": original_two_qubit_ops + swap_cz_equivalent,
            "routed_depth": routed_depth,
            "route_failures": route_failures,
            "cloud_compiler_used": False,
        }

    def _build_topology_aware_layout(
        self,
        ir: dict[str, Any],
        graph: dict[int, set[int]],
        num_physical_qubits: int,
    ) -> dict[int, int]:
        load = ir.get("qubit_load_info", {})
        data_qubits = int(load.get("data_loading_qubits", 0))
        num_sites = int(load.get("num_sites", 0))
        qubits_per_site = max(1, int(load.get("qubits_per_site", 1)))
        if data_qubits <= 0 or data_qubits > num_physical_qubits:
            return {}

        ops = ir.get("operations", [])
        twoq_edges: list[tuple[int, int]] = []
        if isinstance(ops, list):
            for op in ops:
                if not isinstance(op, dict):
                    continue
                if str(op.get("gate", "")).lower() in {"cz", "cx", "swap"}:
                    qubits = op.get("qubits", [])
                    if isinstance(qubits, list) and len(qubits) == 2:
                        twoq_edges.append((int(qubits[0]), int(qubits[1])))

        logical_roots = [i * qubits_per_site for i in range(num_sites)]
        root_set = set(logical_roots)
        physical_order = sorted(graph, key=lambda q: (-len(graph.get(q, ())), q))
        if not physical_order:
            return {}

        layout: dict[int, int] = {}
        used: set[int] = set()
        if twoq_edges:
            adjacency: dict[int, set[int]] = {}
            for a, b in twoq_edges:
                adjacency.setdefault(a, set()).add(b)
                adjacency.setdefault(b, set()).add(a)
            start_logical = max(adjacency, key=lambda q: len(adjacency[q]))
            start_physical = physical_order[0]
            layout[start_logical] = start_physical
            used.add(start_physical)
            queue: deque[int] = deque([start_logical])
            while queue:
                logical = queue.popleft()
                for nxt in sorted(adjacency.get(logical, ())):
                    if nxt in layout:
                        continue
                    candidate = self._nearest_unused_physical(graph, layout[logical], used)
                    if candidate is None:
                        return {}
                    layout[nxt] = candidate
                    used.add(candidate)
                    queue.append(nxt)

        for root in logical_roots:
            if root in layout:
                continue
            anchor = next(iter(layout.values()), physical_order[0])
            candidate = self._nearest_unused_physical(graph, anchor, used)
            if candidate is None:
                return {}
            layout[root] = candidate
            used.add(candidate)

        for site in range(num_sites):
            root_logical = site * qubits_per_site
            root_physical = layout[root_logical]
            for offset in range(qubits_per_site):
                logical = root_logical + offset
                if logical >= data_qubits or logical in layout:
                    continue
                candidate = self._nearest_unused_physical(graph, root_physical, used)
                if candidate is None:
                    return {}
                layout[logical] = candidate
                used.add(candidate)

        for logical in range(data_qubits):
            if logical in layout:
                continue
            candidate = self._nearest_unused_physical(graph, physical_order[0], used)
            if candidate is None:
                return {}
            layout[logical] = candidate
            used.add(candidate)
        return layout

    def _nearest_unused_physical(self, graph: dict[int, set[int]], start: int, used: set[int]) -> int | None:
        if start not in used:
            return start
        seen = {start}
        queue: deque[int] = deque([start])
        while queue:
            node = queue.popleft()
            for nxt in sorted(graph.get(node, ())):
                if nxt in seen:
                    continue
                if nxt not in used:
                    return nxt
                seen.add(nxt)
                queue.append(nxt)
        return None

    def _shortest_path(self, graph: dict[int, set[int]], start: int, goal: int) -> list[int]:
        if start == goal:
            return [start]
        seen = {start}
        queue: deque[tuple[int, list[int]]] = deque([(start, [start])])
        while queue:
            node, path = queue.popleft()
            for nxt in graph.get(node, set()):
                if nxt in seen:
                    continue
                next_path = [*path, nxt]
                if nxt == goal:
                    return next_path
                seen.add(nxt)
                queue.append((nxt, next_path))
        return []

    def _operation_depth(self, ops: list[dict[str, Any]]) -> int:
        qubit_available_at: dict[int, int] = {}
        depth = 0
        for op in ops:
            qubits = [int(q) for q in op.get("qubits", [])]
            layer = max((qubit_available_at.get(q, 0) for q in qubits), default=0) + 1
            for q in qubits:
                qubit_available_at[q] = layer
            depth = max(depth, layer)
        return depth

    def invoke(self, request: TNBuildRequest) -> dict[str, Any]:
        workload = TNWorkloadService(config=self._workload_config(request.tn_mode))
        page = workload.create_page(dataset=request.dataset, samples=request.samples)
        target_backend = str(self.runtime.get("quantum", {}).get("backend_name", "qpanda3-sim"))
        packet = self.exporter.export(page, target_backend=target_backend, allowed_encodings=["fft_topk", "native_mapping"])
        ir = self.exporter.to_quantum_ir(packet)
        ir_cost = self._analyze_ir_cost(ir)
        hardware_cost = self._estimate_hardware_cost(ir)
        preflight_resp = self.quantum.execute({"action": "preflight", "payload": {"ir": ir}})
        preflight = preflight_resp["result"]
        compiled_resp = self.quantum.execute({"action": "compile", "payload": {"ir": ir}})
        compiled = compiled_resp["result"]
        estimate_resp = self.quantum.execute({"action": "estimate", "payload": {"ir": ir}})
        estimate = estimate_resp["result"]
        shots = int(request.shots or self.runtime.get("quantum", {}).get("shots", 512))
        run_resp = self.quantum.execute({"action": "run", "payload": {"compiled": compiled, "shots": shots}})
        run_result = run_resp["result"]
        backend_config = self.quantum.adapter.config
        cloud_execution_mode = str(run_result.metadata.get("execution_mode", run_resp.get("execution_mode", "unknown")))
        return {
            "page_id": page.page_id,
            "tn_mode": page.metadata.extra.get("tn_mode", request.tn_mode),
            "qubits_required": int(page.stats.get("qubits_required", 0)),
            "depth_estimate": int(page.stats.get("depth_estimate", estimate.get("depth_est", 0))),
            "ir_cost": ir_cost,
            "qubit_load_info": dict(ir.get("qubit_load_info", {})),
            "prepare_qubits": int(ir_cost["prepare"]["qubits"]),
            "prepare_gate_depth": int(ir_cost["prepare"]["gate_depth"]),
            "prepare_gate_counts": dict(ir_cost["prepare"]["gate_counts"]),
            "hardware_cost": hardware_cost,
            "preflight": {
                "ok": bool(preflight.ok),
                "warnings": list(preflight.warnings),
                "route_edges": list(preflight.route_edges),
            },
            "load_read_fidelity": float(
                workload.fidelity(
                    request.samples,
                    workload.sampling(page, num_samples=int(self.runtime.get("sample_num_for_fidelity", 64))),
                )
            ),
            "quantum_counts": run_result.counts,
            "quantum_shots": run_result.shots,
            "quantum_backend": run_result.backend_name,
            "quantum_metadata": dict(run_result.metadata),
            "cloud_api_enabled": bool(backend_config.api_base or (backend_config.api_token and cloud_execution_mode == "qcloud_sdk")),
            "cloud_execution_mode": cloud_execution_mode,
        }
