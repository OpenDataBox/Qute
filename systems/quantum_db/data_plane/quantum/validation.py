from __future__ import annotations

from dataclasses import dataclass
from typing import Any


MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_OPERATIONS = 20_000
MAX_COUNTS_KEYS = 16_384
MAX_METADATA_DEPTH = 6
MAX_METADATA_KEY_LENGTH = 128
MAX_WARNINGS = 2_000
MAX_ROUTE_EDGES = 20_000
MAX_ERRORS = 2_000
MIN_SHOTS = 1
MAX_SHOTS = 10_000_000
MIN_LATENCY_MS = 0.0
MAX_LATENCY_MS = 3_600_000.0


class QuantumResponseValidationError(ValueError):
    """Raised when cloud response schema/content is invalid."""


@dataclass(frozen=True)
class ValidationLimits:
    num_qubits: int


def _require_type(value: Any, expected: type | tuple[type, ...], field_name: str) -> None:
    if not isinstance(value, expected):
        raise QuantumResponseValidationError(f"{field_name} has invalid type: expected {expected}, got {type(value)}")


def _validate_str_list(value: Any, field_name: str, *, max_len: int) -> None:
    _require_type(value, list, field_name)
    if len(value) > max_len:
        raise QuantumResponseValidationError(f"{field_name} exceeds limit {max_len}")
    for idx, item in enumerate(value):
        if not isinstance(item, str):
            raise QuantumResponseValidationError(f"{field_name}[{idx}] must be str")


def _validate_metadata(value: Any, field_name: str = "metadata", *, depth: int = 0) -> None:
    if depth > MAX_METADATA_DEPTH:
        raise QuantumResponseValidationError(f"{field_name} depth exceeds limit {MAX_METADATA_DEPTH}")
    if isinstance(value, dict):
        if len(value) > MAX_COUNTS_KEYS:
            raise QuantumResponseValidationError(f"{field_name} has too many keys")
        for k, v in value.items():
            if not isinstance(k, str):
                raise QuantumResponseValidationError(f"{field_name} key must be str")
            if len(k) > MAX_METADATA_KEY_LENGTH:
                raise QuantumResponseValidationError(f"{field_name} key too long")
            _validate_metadata(v, field_name=f"{field_name}.{k}", depth=depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_OPERATIONS:
            raise QuantumResponseValidationError(f"{field_name} list too large")
        for idx, item in enumerate(value):
            _validate_metadata(item, field_name=f"{field_name}[{idx}]", depth=depth + 1)
    elif value is None or isinstance(value, (str, bool, int, float)):
        return
    else:
        raise QuantumResponseValidationError(f"{field_name} contains unsupported type {type(value)}")


def _validate_qubit_list(qubits: Any, field_name: str, limits: ValidationLimits) -> None:
    _require_type(qubits, list, field_name)
    if len(qubits) == 0 or len(qubits) > 8:
        raise QuantumResponseValidationError(f"{field_name} length out of range")
    for idx, q in enumerate(qubits):
        if not isinstance(q, int):
            raise QuantumResponseValidationError(f"{field_name}[{idx}] must be int")
        if q < 0 or q >= limits.num_qubits:
            raise QuantumResponseValidationError(f"{field_name}[{idx}] out of range [0, {limits.num_qubits})")


def _validate_operations(value: Any, limits: ValidationLimits) -> None:
    _require_type(value, list, "operations")
    if len(value) > MAX_OPERATIONS:
        raise QuantumResponseValidationError(f"operations exceeds limit {MAX_OPERATIONS}")
    for idx, op in enumerate(value):
        if not isinstance(op, dict):
            raise QuantumResponseValidationError(f"operations[{idx}] must be object")
        gate = op.get("gate")
        qubits = op.get("qubits")
        if gate is None or qubits is None:
            raise QuantumResponseValidationError(f"operations[{idx}] missing required fields")
        if not isinstance(gate, str):
            raise QuantumResponseValidationError(f"operations[{idx}].gate must be str")
        _validate_qubit_list(qubits, f"operations[{idx}].qubits", limits)


def validate_preflight_response(body: dict[str, Any], *, limits: ValidationLimits) -> None:
    allowed = {"ok", "fatal_errors", "warnings", "route_edges"}
    for key in body:
        if key not in allowed:
            raise QuantumResponseValidationError(f"preflight unexpected field: {key}")
    if "ok" in body:
        _require_type(body["ok"], bool, "ok")
    if "fatal_errors" in body:
        _validate_str_list(body["fatal_errors"], "fatal_errors", max_len=MAX_ERRORS)
    if "warnings" in body:
        _validate_str_list(body["warnings"], "warnings", max_len=MAX_WARNINGS)
    if "route_edges" in body:
        edges = body["route_edges"]
        _require_type(edges, list, "route_edges")
        if len(edges) > MAX_ROUTE_EDGES:
            raise QuantumResponseValidationError("route_edges exceeds limit")
        for idx, edge in enumerate(edges):
            _require_type(edge, (list, tuple), f"route_edges[{idx}]")
            if len(edge) != 2:
                raise QuantumResponseValidationError(f"route_edges[{idx}] must have length 2")
            _validate_qubit_list(list(edge), f"route_edges[{idx}]", limits)


def validate_compile_response(body: dict[str, Any], *, limits: ValidationLimits) -> None:
    required = {"operations"}
    optional = {"model_id", "backend_name", "metadata"}
    for key in body:
        if key not in required | optional:
            raise QuantumResponseValidationError(f"compile unexpected field: {key}")
    for key in required:
        if key not in body:
            raise QuantumResponseValidationError(f"compile missing required field: {key}")
    _validate_operations(body["operations"], limits)
    if "model_id" in body:
        _require_type(body["model_id"], str, "model_id")
    if "backend_name" in body:
        _require_type(body["backend_name"], str, "backend_name")
    if "metadata" in body:
        _validate_metadata(body["metadata"])


def validate_estimate_response(body: dict[str, Any]) -> None:
    required = {"num_ops", "two_qubit_ops", "depth_est", "backend"}
    for key in required:
        if key not in body:
            raise QuantumResponseValidationError(f"estimate missing required field: {key}")
    for field in ("num_ops", "two_qubit_ops", "depth_est"):
        val = body[field]
        if not isinstance(val, int) or val < 0 or val > MAX_OPERATIONS:
            raise QuantumResponseValidationError(f"{field} out of range")
    _require_type(body["backend"], str, "backend")


def validate_run_response(body: dict[str, Any], *, limits: ValidationLimits) -> None:
    required = {"counts", "shots", "latency_ms"}
    optional = {"model_id", "backend_name", "metadata"}
    for key in body:
        if key not in required | optional:
            raise QuantumResponseValidationError(f"run unexpected field: {key}")
    for key in required:
        if key not in body:
            raise QuantumResponseValidationError(f"run missing required field: {key}")

    counts = body["counts"]
    _require_type(counts, dict, "counts")
    if len(counts) > MAX_COUNTS_KEYS:
        raise QuantumResponseValidationError(f"counts exceeds limit {MAX_COUNTS_KEYS}")
    for bitstring, count in counts.items():
        if not isinstance(bitstring, str):
            raise QuantumResponseValidationError("counts key must be str")
        if not isinstance(count, int) or count < 0:
            raise QuantumResponseValidationError("counts value must be non-negative int")

    shots = body["shots"]
    if not isinstance(shots, int) or shots < MIN_SHOTS or shots > MAX_SHOTS:
        raise QuantumResponseValidationError(f"shots out of range [{MIN_SHOTS}, {MAX_SHOTS}]")

    latency = body["latency_ms"]
    if not isinstance(latency, (int, float)) or latency < MIN_LATENCY_MS or latency > MAX_LATENCY_MS:
        raise QuantumResponseValidationError(f"latency_ms out of range [{MIN_LATENCY_MS}, {MAX_LATENCY_MS}]")

    if "model_id" in body:
        _require_type(body["model_id"], str, "model_id")
    if "backend_name" in body:
        _require_type(body["backend_name"], str, "backend_name")
    if "metadata" in body:
        _validate_metadata(body["metadata"])
