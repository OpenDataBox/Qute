from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class BackendConfig:
    backend_name: str = "qpanda3-sim"
    num_qubits: int = 16
    num_couplers: int = 0
    coupling_map: list[tuple[int, int]] = field(default_factory=list)
    basis_gates: list[str] = field(default_factory=lambda: ["u3", "cz"])
    chip_name: str = "default"
    calibration_epoch: str = "default"
    api_base: str = ""
    api_token: str = ""
    qcloud_backend_name: str = ""
    enforce_https: bool = True
    allowed_hosts: list[str] = field(default_factory=list)
    timeout_sec: int = 20
    allow_local_fallback: bool = False
    no_fallback_actions: tuple[str, ...] = ("compile", "run")


@dataclass
class PreflightReport:
    ok: bool
    fatal_errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    route_edges: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class CompiledProgram:
    model_id: str
    backend_name: str
    operations: list[dict[str, Any]]
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunResult:
    model_id: str
    backend_name: str
    counts: dict[str, int]
    shots: int
    latency_ms: float
    metadata: dict[str, Any] = field(default_factory=dict)
