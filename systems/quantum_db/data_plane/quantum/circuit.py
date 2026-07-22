from __future__ import annotations

from typing import Any

from data_plane.quantum.backend import CompiledProgram


SUPPORTED_GATES: frozenset[str] = frozenset({"h", "x", "y", "z", "rx", "ry", "rz", "u3", "cx", "cz", "measure", "swap"})


def translate_ir_to_program(ir_packet: dict[str, Any], *, backend_name: str) -> CompiledProgram:
    model_id = str(ir_packet.get("model_id", "")).strip()
    if not model_id:
        raise ValueError("IR missing model_id")

    raw_ops = ir_packet.get("operations")
    operations: list[dict[str, Any]] = []
    if isinstance(raw_ops, list):
        for idx, op in enumerate(raw_ops):
            if not isinstance(op, dict):
                raise TypeError(f"operation at {idx} must be a mapping")
            gate = str(op.get("gate", "")).strip().lower()
            if gate not in SUPPORTED_GATES:
                raise ValueError(f"unsupported gate: {gate!r} at op#{idx}")
            operations.append(dict(op))
    metadata: dict[str, Any] = {"ir_version": ir_packet.get("ir_version", "v1")}
    # Keep the bounded, non-secret hardware-probe contract visible in the result
    # so experiment output can be interpreted without inspecting raw provider data.
    for key in ("probe_contract", "marked_addresses", "iterations", "expected_marked_state", "ideal_marked_probability",
                "operation_count", "two_qubit_gate_count"):
        if key in ir_packet:
            metadata[key] = ir_packet[key]
    return CompiledProgram(model_id=model_id, backend_name=backend_name, operations=operations, metadata=metadata)
