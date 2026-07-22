from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from data_plane.tn.page import TNPage


@dataclass
class QuantumExportPacket:
    """导出到量子层的标准包。"""

    model_id: str
    layout: str
    encoding: str
    tensors: list[Any] = field(default_factory=list)
    constraints: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    ir_version: str = "v1"


class TNExporter:
    """将 TN 结果导出为量子层可消费对象，不直接调用量子后端。"""

    __slots__ = ("bus",)

    def __init__(self, bus: Any | None = None) -> None:
        self.bus = bus

    def export(
        self,
        page: TNPage,
        *,
        target_backend: str,
        max_two_qubit_depth: int | None = None,
        allowed_encodings: list[str] | None = None,
        graph_hardware: dict[str, Any] | None = None,
    ) -> QuantumExportPacket:
        constraints: dict[str, Any] = {"target_backend": target_backend}
        if max_two_qubit_depth is not None:
            constraints["max_two_qubit_depth"] = max_two_qubit_depth
        if allowed_encodings is not None:
            constraints["allowed_encodings"] = list(allowed_encodings)

        metadata = {
            "graph_data_ref": page.metadata.graph_data_ref,
            "graph_hardware_ref": page.metadata.graph_hardware_ref,
            "mapping_ref": page.metadata.mapping_ref,
            "physical_dims": tuple(page.metadata.physical_dims),
            "bond_dims": tuple(page.metadata.bond_dims),
            "tn_mode": page.metadata.extra.get("tn_mode", ""),
            "extra": dict(page.metadata.extra),
            "stats": dict(page.stats),
            "artifacts": dict(page.artifacts),
            "logical_to_physical": dict(page.artifacts.get("logical_to_physical", {})),
        }
        if graph_hardware is not None:
            metadata["graph_hardware"] = graph_hardware

        packet = QuantumExportPacket(
            model_id=page.page_id,
            layout=page.metadata.layout,
            encoding=page.metadata.encoding,
            tensors=list(page.tensors),
            constraints=constraints,
            metadata=metadata,
        )
        self.validate(packet)
        return packet

    def export_via_bus(self, page: TNPage, *, target_backend: str, metadata: dict[str, Any] | None = None) -> Any:
        if self.bus is None:
            return self.export(page, target_backend=target_backend)
        payload = {
            "target": "exporter",
            "action": "export",
            "payload": {
                "page_id": page.page_id,
                "target_backend": target_backend,
            },
        }
        sender = getattr(self.bus, "send", None)
        if callable(sender):
            return sender("tn.execute", payload, lane="command", metadata=metadata)
        return self.export(page, target_backend=target_backend)

    def validate(self, packet: QuantumExportPacket) -> None:
        if not packet.model_id.strip():
            raise ValueError("model_id must not be empty")
        if packet.layout not in {"mps", "tt", "tree"}:
            raise ValueError(f"unsupported layout: {packet.layout}")
        if not packet.constraints.get("target_backend"):
            raise ValueError("target_backend is required")

        allowed = packet.constraints.get("allowed_encodings")
        if allowed and packet.encoding not in set(allowed):
            raise ValueError(f"encoding {packet.encoding!r} not in allowed_encodings")

    def validate_ir_contract(self, ir: dict[str, Any]) -> None:
        if not str(ir.get("model_id", "")).strip():
            raise ValueError("IR missing model_id")
        if not isinstance(ir.get("operations", []), list):
            raise TypeError("IR operations must be a list")
        if "target_backend" not in ir:
            raise ValueError("IR missing target_backend")

    def _effective_scalar_count(self, packet: QuantumExportPacket) -> int:
        physical_dims = packet.metadata.get("physical_dims", ())
        bond_dims = packet.metadata.get("bond_dims", ())
        count = sum(int(dim) for dim in physical_dims) + sum(int(dim) for dim in bond_dims)
        return max(1, count)

    def to_quantum_ir(self, packet: QuantumExportPacket) -> dict[str, Any]:
        """预留量子层通行接口：返回硬件无关 IR。"""
        ops: list[dict[str, Any]] = []
        stats = packet.metadata.get("stats", {})
        physical_dims = packet.metadata.get("physical_dims", ())
        num_sites = max(1, len(packet.tensors))
        if physical_dims:
            max_phys_dim = max(int(dim) for dim in physical_dims)
        else:
            max_phys_dim = 2
        qubits_per_site = max(1, int(math.ceil(math.log2(max(2, max_phys_dim)))))
        effective_scalars = self._effective_scalar_count(packet)
        index_qubits = max(1, int(math.ceil(math.log2(max(2, effective_scalars)))))
        value_precision_qubits = int(packet.metadata.get("extra", {}).get("native_mapping", {}).get("value_precision_qubits", 8))
        site_qubits = max(1, int(math.ceil(math.log2(max(2, num_sites)))))
        phys_qubits = qubits_per_site
        bond_dims = tuple(int(dim) for dim in packet.metadata.get("bond_dims", ()))
        max_bond_dim = max(bond_dims, default=1)
        bond_qubits = max(1, int(math.ceil(math.log2(max(2, max_bond_dim)))))
        tn_mode = str(packet.metadata.get("tn_mode", packet.metadata.get("extra", {}).get("tn_mode", "")) or "")
        if not tn_mode:
            tn_mode = "native_mapping" if packet.encoding == "native_mapping" else ("tree" if packet.layout == "tree" else "mps_linear")
        native_register_qubits = index_qubits + value_precision_qubits
        mps_streaming_qubits = site_qubits + phys_qubits + 2 * bond_qubits + value_precision_qubits
        tree_frontier_qubits = site_qubits
        materialized_table_qubits = effective_scalars if tn_mode == "native_mapping" else 0
        core_load_info = []
        physical_dims_tuple = tuple(int(dim) for dim in physical_dims)
        for core_idx in range(num_sites):
            physical_dim = physical_dims_tuple[core_idx] if core_idx < len(physical_dims_tuple) else max_phys_dim
            left_bond_dim = 1 if core_idx == 0 else (bond_dims[core_idx - 1] if core_idx - 1 < len(bond_dims) else 1)
            right_bond_dim = 1 if core_idx >= len(bond_dims) else bond_dims[core_idx]
            core_phys_qubits = max(1, int(math.ceil(math.log2(max(2, physical_dim)))))
            core_left_bond_qubits = 0 if core_idx == 0 else max(1, int(math.ceil(math.log2(max(2, left_bond_dim)))))
            core_right_bond_qubits = 0 if core_idx == num_sites - 1 else max(1, int(math.ceil(math.log2(max(2, right_bond_dim)))))
            core_information_qubits = core_phys_qubits + core_left_bond_qubits + core_right_bond_qubits + value_precision_qubits
            core_payload_scalars = physical_dim + (0 if core_idx == 0 else left_bond_dim) + (0 if core_idx == num_sites - 1 else right_bond_dim)
            core_load_info.append(
                {
                    "core_index": core_idx,
                    "physical_dim": physical_dim,
                    "left_bond_dim": left_bond_dim,
                    "right_bond_dim": right_bond_dim,
                    "physical_qubits": core_phys_qubits,
                    "left_bond_qubits": core_left_bond_qubits,
                    "right_bond_qubits": core_right_bond_qubits,
                    "value_precision_qubits": value_precision_qubits,
                    "information_qubits": core_information_qubits,
                    "payload_scalars": core_payload_scalars,
                    "dense_scalar_count": left_bond_dim * physical_dim * right_bond_dim,
                    "local_marginal_scalars": physical_dim,
                    "left_bond_rank_scalars": 0 if core_idx == 0 else left_bond_dim,
                    "right_bond_rank_scalars": 0 if core_idx == num_sites - 1 else right_bond_dim,
                }
            )
        mps_all_core_qubits = sum(core["information_qubits"] for core in core_load_info)
        core_start_indices: list[int] = []
        cursor = 0
        for core in core_load_info:
            core_start_indices.append(cursor)
            cursor += int(core["information_qubits"])
        max_core_information_qubits = max((int(core["information_qubits"]) for core in core_load_info), default=1)
        max_core_payload_scalars = max((int(core["payload_scalars"]) for core in core_load_info), default=1)
        total_core_payload_scalars = sum(int(core["payload_scalars"]) for core in core_load_info)
        core_address_auxiliary_qubits = site_qubits * num_sites
        if tn_mode == "native_mapping":
            num_qubits = native_register_qubits + materialized_table_qubits
        elif tn_mode == "tree":
            num_qubits = mps_all_core_qubits + core_address_auxiliary_qubits + tree_frontier_qubits
        else:
            num_qubits = mps_all_core_qubits + core_address_auxiliary_qubits
        if tn_mode == "native_mapping":
            information_qubits = materialized_table_qubits
            logical_auxiliary_qubits = native_register_qubits
        elif tn_mode == "tree":
            information_qubits = mps_all_core_qubits
            logical_auxiliary_qubits = core_address_auxiliary_qubits + tree_frontier_qubits
        else:
            information_qubits = mps_all_core_qubits
            logical_auxiliary_qubits = core_address_auxiliary_qubits
        qubit_load_info = {
            "num_sites": num_sites,
            "num_cores": num_sites,
            "max_phys_dim": max_phys_dim,
            "qubits_per_site": qubits_per_site,
            "data_loading_qubits": num_qubits,
            "definition": (
                "mps_linear streams one tensor with site, physical, left/right bond, and value registers; "
                "tree adds frontier/level control qubits for parallel merging; "
                "native_mapping materializes the full compressed table plus address/value registers"
            ),
            "includes_ancilla_or_routing_qubits": False,
            "effective_scalar_count": effective_scalars,
            "index_qubits": index_qubits,
            "site_qubits": site_qubits,
            "phys_qubits": phys_qubits,
            "bond_qubits": bond_qubits,
            "value_precision_qubits": value_precision_qubits,
            "mps_streaming_qubits": mps_streaming_qubits,
            "tree_frontier_qubits": tree_frontier_qubits,
            "mps_all_core_qubits": mps_all_core_qubits,
            "core_address_auxiliary_qubits": core_address_auxiliary_qubits,
            "tree_all_core_qubits": mps_all_core_qubits + core_address_auxiliary_qubits + tree_frontier_qubits,
            "native_register_qubits": native_register_qubits,
            "materialized_table_qubits": materialized_table_qubits,
            "information_qubits": information_qubits,
            "logical_auxiliary_qubits": logical_auxiliary_qubits,
            "core_load_info": core_load_info,
            "core_start_indices": core_start_indices,
            "core_load_summary": {
                "dense_scalar_count": sum(core["dense_scalar_count"] for core in core_load_info),
                "local_marginal_scalars": sum(core["local_marginal_scalars"] for core in core_load_info),
                "retained_bond_rank_scalars": sum(bond_dims),
                "all_core_information_qubits": mps_all_core_qubits,
                "max_core_information_qubits": max_core_information_qubits,
                "max_core_payload_scalars": max_core_payload_scalars,
                "total_core_payload_scalars": total_core_payload_scalars,
            },
        }

        # prepare layer: initialize every logical qubit needed by the loader.
        for i in range(num_qubits):
            ops.append({"gate": "u3", "qubits": [i], "params": [0.0, 0.0, 0.0]})

        site_roots = list(range(num_qubits))
        if tn_mode == "native_mapping":
            # Native direct mapping materializes every compressed-table entry and
            # touches a shared address/value register for each parameter. Reusing
            # the register makes the loader depth scale with table cardinality.
            shared_register = 0
            for _ in range(effective_scalars):
                ops.append({"gate": "u3", "qubits": [shared_register], "params": [0.0, 0.0, 0.0]})
        elif tn_mode == "tree":
            for step in range(max_core_payload_scalars):
                for core, root in zip(core_load_info, core_start_indices, strict=False):
                    if step < int(core["payload_scalars"]):
                        ops.append({"gate": "u3", "qubits": [root], "params": [0.0, 0.0, 0.0]})
            active = list(core_start_indices)
            while len(active) > 1:
                next_active: list[int] = []
                for i in range(0, len(active), 2):
                    if i + 1 < len(active):
                        ops.append({"gate": "cz", "qubits": [active[i], active[i + 1]]})
                    next_active.append(active[i])
                active = next_active
        elif tn_mode == "mps_linear":
            for step in range(max_core_payload_scalars):
                for core, root in zip(core_load_info, core_start_indices, strict=False):
                    if step < int(core["payload_scalars"]):
                        ops.append({"gate": "u3", "qubits": [root], "params": [0.0, 0.0, 0.0]})
            for i in range(max(0, len(core_start_indices) - 1)):
                ops.append({"gate": "cz", "qubits": [core_start_indices[i], core_start_indices[i + 1]]})
        else:
            raise ValueError(f"unsupported tn_mode for quantum IR: {tn_mode}")

        for i in range(num_qubits):
            ops.append({"gate": "measure", "qubits": [i], "cbit": i})

        ir = {
            "ir_version": packet.ir_version,
            "model_id": packet.model_id,
            "layout": packet.layout,
            "encoding": packet.encoding,
            "tn_mode": tn_mode,
            "target_backend": packet.constraints.get("target_backend"),
            "constraints": packet.constraints,
            "logical_to_physical": packet.metadata.get("logical_to_physical", {}),
            "operations": ops,
            "qubit_load_info": qubit_load_info,
            "metadata": packet.metadata,
        }
        self.validate_ir_contract(ir)
        return ir
