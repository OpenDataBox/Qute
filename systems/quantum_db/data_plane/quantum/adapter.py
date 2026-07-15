from __future__ import annotations

import random
import time
import logging
import hashlib
from typing import Any
import ipaddress
from urllib.parse import urlparse

import json
from socket import timeout as SocketTimeout
from urllib.error import HTTPError, URLError
from urllib import request as urllib_request

from data_plane.quantum.backend import BackendConfig, CompiledProgram, PreflightReport, RunResult
from data_plane.quantum.circuit import translate_ir_to_program
from data_plane.quantum.validation import (
    MAX_RESPONSE_BYTES,
    QuantumResponseValidationError,
    ValidationLimits,
    validate_compile_response,
    validate_estimate_response,
    validate_preflight_response,
    validate_run_response,
)


class Qpanda3Adapter:
    __slots__ = ("config", "_rng")

    def __init__(self, config: BackendConfig | None = None, *, seed: int = 7) -> None:
        self.config = config or BackendConfig()
        self._rng = random.Random(seed)

    def _headers(self, *, include_auth: bool) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if include_auth and self.config.api_token:
            headers["Authorization"] = f"Bearer {self.config.api_token}"
        return headers

    def _qcloud_sdk_enabled(self) -> bool:
        return bool(self.config.api_token and not self.config.api_base)

    def _qcloud_backend_name(self) -> str:
        return self.config.qcloud_backend_name or self.config.backend_name or "full_amplitude"

    def _build_qcloud_program(self, operations: list[dict[str, Any]]) -> Any:
        try:
            from pyqpanda3 import core
        except Exception as exc:
            raise RuntimeError(f"pyqpanda3 SDK is not importable: {exc}") from exc

        prog = core.QProg()
        cbits: set[int] = set()
        for idx, op in enumerate(operations):
            gate = str(op.get("gate", "")).strip().lower()
            qubits = [int(q) for q in op.get("qubits", [])]
            params = list(op.get("params", []))
            try:
                if gate == "h":
                    prog << core.H(qubits[0])
                elif gate == "x":
                    prog << core.X(qubits[0])
                elif gate == "y":
                    prog << core.Y(qubits[0])
                elif gate == "z":
                    prog << core.Z(qubits[0])
                elif gate == "rx":
                    prog << core.RX(qubits[0], float(params[0]))
                elif gate == "ry":
                    prog << core.RY(qubits[0], float(params[0]))
                elif gate == "rz":
                    prog << core.RZ(qubits[0], float(params[0]))
                elif gate == "u3":
                    theta, phi, lam = (list(params) + [0.0, 0.0, 0.0])[:3]
                    prog << core.U3(qubits[0], float(theta), float(phi), float(lam))
                elif gate == "cx":
                    prog << core.CNOT(qubits[0], qubits[1])
                elif gate == "cz":
                    prog << core.CZ(qubits[0], qubits[1])
                elif gate == "swap":
                    prog << core.SWAP(qubits[0], qubits[1])
                elif gate == "measure":
                    cbit = int(op.get("cbit", qubits[0]))
                    cbits.add(cbit)
                    # Keep the serialized program unambiguous for the cloud
                    # backend while preserving the requested cbit mapping.
                    prog << core.measure(qubits[0], cbit)
                else:
                    raise ValueError(f"unsupported qcloud SDK gate: {gate!r}")
            except Exception as exc:
                raise ValueError(f"failed to build qcloud op#{idx} gate={gate!r}: {exc}") from exc
        return prog

    def _qcloud_service_backend(self) -> Any:
        try:
            from pyqpanda3.qcloud import QCloudService
        except Exception as exc:
            raise RuntimeError(f"pyqpanda3 qcloud SDK is not importable: {exc}") from exc
        service = QCloudService(self.config.api_token)
        return service.backend(self._qcloud_backend_name())

    def _qcloud_options(self) -> Any:
        try:
            from pyqpanda3.qcloud import QCloudOptions
        except Exception as exc:
            raise RuntimeError(f"pyqpanda3 qcloud SDK is not importable: {exc}") from exc
        options = QCloudOptions()
        for method_name in ("set_amend", "set_mapping"):
            method = getattr(options, method_name, None)
            if callable(method):
                method(True)
        return options

    def _qcloud_run(self, compiled_program: CompiledProgram, *, shots: int, wait_for_result: bool = False) -> RunResult:
        start = time.perf_counter()
        backend = self._qcloud_service_backend()
        prog = self._build_qcloud_program(compiled_program.operations)
        options = self._qcloud_options()
        job = backend.run(prog, shots=shots, options=options)
        job_id = ""
        status = ""
        try:
            job_id = str(job.job_id())
        except Exception:
            job_id = ""
        try:
            status = str(job.status())
        except Exception:
            status = ""
        counts: dict[str, int] = {}
        counts_source = ""
        result_diagnostics: dict[str, str] = {}
        result_pending = status and "FINISH" not in status.upper()
        if result_pending and wait_for_result:
            result = self._qcloud_result_with_counts(job)
            try:
                status = str(job.status())
            except Exception:
                status = "FINISHED"
            result_pending = False
        if not result_pending:
            if "result" not in locals():
                result = self._qcloud_result_with_counts(job)
            counts, counts_source = self._extract_qcloud_counts(result)
            result_diagnostics = self._qcloud_result_diagnostics(result)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return RunResult(
            model_id=compiled_program.model_id,
            backend_name=self._qcloud_backend_name(),
            counts=counts,
            shots=shots,
            latency_ms=elapsed_ms,
            metadata={
                "execution_mode": "qcloud_sdk",
                "job_id": job_id,
                "status": status,
                "backend": self._qcloud_backend_name(),
                "result_pending": result_pending,
                "counts_source": counts_source,
                **{key: compiled_program.metadata[key] for key in
                   ("probe_contract", "marked_addresses", "iterations", "expected_marked_state", "ideal_marked_probability",
                    "operation_count", "two_qubit_gate_count")
                   if key in compiled_program.metadata},
                **result_diagnostics,
            },
        )

    @staticmethod
    def _qcloud_result_with_counts(job: Any) -> Any:
        """Request the optional result fields required by QCloud's count decoder.

        `job.result()` returns only the provider's default task-result field in
        some pyQPanda3 releases.  Such a response can report FINISHED but leave
        `get_counts()` empty.  Requesting `probCount` and `measureQubits` is
        read-only and does not submit another quantum task.  Old SDKs that do
        not accept keyword arguments retain the default call path.
        """
        try:
            return job.result(keys=["probCount", "measureQubits"])
        except (TypeError, ValueError):
            return job.result()
        except RuntimeError as exc:
            # A few older service/SDK combinations accept result() but reject
            # optional field names.  Preserve the completed job's default result
            # in that narrow compatibility case; real provider/task failures are
            # propagated to the caller.
            message = str(exc).lower()
            if "key" in message and any(word in message for word in ("unknown", "unsupported", "invalid")):
                return job.result()
            raise

    @staticmethod
    def _extract_qcloud_counts(result: Any) -> tuple[dict[str, int], str]:
        """Handle SDK releases that expose binary counts through different accessors."""
        attempts: list[tuple[str, Any]] = []
        try:
            from pyqpanda3.qcloud import DataBase
            attempts.append(("binary", lambda: result.get_counts(base=DataBase.Binary)))
        except Exception:
            pass
        attempts.append(("default", lambda: result.get_counts()))
        for name, getter in attempts:
            try:
                parsed = {str(key): int(value) for key, value in dict(getter()).items()}
                if parsed:
                    return parsed, name
            except Exception:
                continue
        try:
            distributions = result.get_counts_list()
            merged: dict[str, int] = {}
            for distribution in distributions:
                for key, value in dict(distribution).items():
                    merged[str(key)] = merged.get(str(key), 0) + int(value)
            if merged:
                return merged, "counts_list"
        except Exception:
            pass
        try:
            parsed = Qpanda3Adapter._parse_qcloud_prob_count(result.prob_count_raw())
            if parsed:
                return parsed, "prob_count_raw"
        except Exception:
            pass
        # Keep only a digest of the raw provider response for diagnosis; raw content
        # can be large and must never be copied into sidecar results or logs.
        try:
            raw = str(result.origin_data())
            digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]
            return {}, f"unavailable:origin_sha256:{digest}"
        except Exception:
            return {}, "unavailable"

    @staticmethod
    def _parse_qcloud_prob_count(raw: Any) -> dict[str, int]:
        """Parse the documented ``probCount`` JSON field without exposing it.

        The cloud service has returned this field both as an object and as a
        JSON-encoded string across SDK releases.  Accept only complete binary
        outcome maps with non-negative integral counts; malformed or unexpected
        provider data remains unavailable rather than being interpreted as SQL
        candidates.
        """
        if not isinstance(raw, str) or not raw or len(raw) > MAX_RESPONSE_BYTES:
            return {}
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
        return Qpanda3Adapter._find_qcloud_count_map(payload)

    @staticmethod
    def _find_qcloud_count_map(payload: Any, *, depth: int = 0) -> dict[str, int]:
        if depth > 3:
            return {}
        if isinstance(payload, str):
            if len(payload) > MAX_RESPONSE_BYTES:
                return {}
            try:
                return Qpanda3Adapter._find_qcloud_count_map(json.loads(payload), depth=depth + 1)
            except (TypeError, ValueError, json.JSONDecodeError):
                return {}
        if not isinstance(payload, dict):
            return {}
        counts: dict[str, int] = {}
        for key, value in payload.items():
            outcome = str(key)
            if not outcome or any(bit not in "01" for bit in outcome):
                counts = {}
                break
            if isinstance(value, bool):
                counts = {}
                break
            try:
                count = int(value)
            except (TypeError, ValueError):
                counts = {}
                break
            if count < 0 or (isinstance(value, float) and not value.is_integer()):
                counts = {}
                break
            counts[outcome] = count
        if counts:
            return counts
        for field in ("probCount", "counts", "result", "data", "taskResult"):
            if field in payload:
                found = Qpanda3Adapter._find_qcloud_count_map(payload[field], depth=depth + 1)
                if found:
                    return found
        return {}

    @staticmethod
    def _qcloud_result_diagnostics(result: Any) -> dict[str, str]:
        """Expose bounded non-secret fields useful when providers omit counts."""
        diagnostics: dict[str, str] = {}
        for field, method_name in (("provider_error", "error_message"), ("measure_qubits", "measure_qubits")):
            try:
                value = str(getattr(result, method_name)())
                if value:
                    diagnostics[field] = value[:1024]
            except Exception:
                pass
        return diagnostics

    def _is_private_or_local_host(self, host: str) -> bool:
        host_lower = host.lower()
        if host_lower == "localhost":
            return True
        try:
            ip = ipaddress.ip_address(host_lower)
        except ValueError:
            return False
        return bool(
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_unspecified
            or ip.is_reserved
            or ip.is_multicast
        )

    def _validate_cloud_target(self) -> tuple[str, str]:
        parsed = urlparse(self.config.api_base)
        scheme = (parsed.scheme or "").lower()
        host = parsed.hostname or ""
        if self.config.enforce_https and scheme != "https":
            raise ValueError(f"unsafe api_base scheme: {scheme or '<empty>'}")
        if not host:
            raise ValueError("api_base host is empty")
        if self._is_private_or_local_host(host):
            raise ValueError(f"api_base host is local/private: {host}")
        normalized_allowed_hosts = {h.lower() for h in self.config.allowed_hosts}
        if host.lower() not in normalized_allowed_hosts:
            raise ValueError(f"api_base host not in allowed_hosts: {host}")
        return parsed.geturl().rstrip("/"), host

    def _cloud_post(self, path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not self.config.api_base:
            return None
        try:
            safe_api_base, safe_host = self._validate_cloud_target()
        except Exception:
            logging.getLogger(__name__).exception("blocked unsafe cloud endpoint access")
            raise
        url = safe_api_base + path
        data = json.dumps(payload).encode("utf-8")
        req = urllib_request.Request(url=url, data=data, headers=self._headers(include_auth=bool(safe_host)), method="POST")
        with urllib_request.urlopen(req, timeout=self.config.timeout_sec) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise QuantumResponseValidationError(f"cloud response too large: > {MAX_RESPONSE_BYTES} bytes")
            body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict):
            raise TypeError("cloud response must be JSON object")
        return body

    def _fallback_allowed(self, action: str) -> bool:
        return self.config.allow_local_fallback and action not in set(self.config.no_fallback_actions)

    def _record_security_event(self, *, action: str, host: str, exc: Exception, trace_id: str | None, fallback: bool) -> None:
        event = {
            "event": "quantum_cloud_failure",
            "action": action,
            "host": host,
            "exception_type": type(exc).__name__,
            "trace_id": trace_id or "",
            "fallback": fallback,
        }
        print(json.dumps(event, ensure_ascii=False, sort_keys=True))

    def _cloud_host(self) -> str:
        if not self.config.api_base:
            return ""
        parsed = urlparse(self.config.api_base)
        if not parsed.scheme or not parsed.hostname:
            return "<invalid-api-base>"
        return parsed.hostname

    def preflight(self, ir_packet: dict[str, Any], *, trace_id: str | None = None) -> PreflightReport:
        if self._qcloud_sdk_enabled():
            try:
                translate_ir_to_program(ir_packet, backend_name=self._qcloud_backend_name())
                backend = self._qcloud_service_backend()
                chip_info = getattr(backend, "chip_info", None)
                warnings: list[str] = []
                if callable(chip_info):
                    info = chip_info()
                    for name in ("qubits_num", "available_qubits"):
                        method = getattr(info, name, None)
                        if callable(method):
                            warnings.append(f"{name}={method()}")
                return PreflightReport(ok=True, warnings=warnings, route_edges=[])
            except (ImportError, RuntimeError, ValueError, TypeError, OSError) as exc:
                fallback = self._fallback_allowed("preflight")
                self._record_security_event(action="preflight", host="qcloud-sdk", exc=exc, trace_id=trace_id, fallback=fallback)
                if not fallback:
                    raise

        try:
            body = self._cloud_post("/preflight", {"ir": ir_packet, "backend": self.config.backend_name})
            if body is not None:
                validate_preflight_response(body, limits=ValidationLimits(num_qubits=self.config.num_qubits))
                return PreflightReport(
                    ok=bool(body.get("ok", True)),
                    fatal_errors=list(body.get("fatal_errors", [])),
                    warnings=list(body.get("warnings", [])),
                    route_edges=[tuple(edge) for edge in body.get("route_edges", [])],
                )
        except (HTTPError, URLError, SocketTimeout, TimeoutError, json.JSONDecodeError, TypeError, ValueError) as exc:
            fallback = self._fallback_allowed("preflight")
            self._record_security_event(action="preflight", host=self._cloud_host(), exc=exc, trace_id=trace_id, fallback=fallback)
            if not fallback:
                raise

        mapping = ir_packet.get("logical_to_physical", {})
        coupling = {tuple(sorted(edge)) for edge in self.config.coupling_map}
        route_edges: list[tuple[int, int]] = []
        warnings: list[str] = []
        if not mapping:
            warnings.append("logical_to_physical mapping is empty")
        for op in ir_packet.get("operations", []):
            if not isinstance(op, dict):
                continue
            gate = str(op.get("gate", "")).lower()
            qubits = op.get("qubits", [])
            if gate in {"cx", "cz"} and isinstance(qubits, list) and len(qubits) == 2:
                q0 = mapping.get(str(qubits[0]), qubits[0])
                q1 = mapping.get(str(qubits[1]), qubits[1])
                edge = tuple(sorted((int(q0), int(q1))))
                if coupling and edge not in coupling:
                    route_edges.append(edge)
        return PreflightReport(ok=True, warnings=warnings, route_edges=route_edges)

    def compile(self, ir_packet: dict[str, Any], *, trace_id: str | None = None) -> CompiledProgram:
        if self._qcloud_sdk_enabled():
            try:
                program = translate_ir_to_program(ir_packet, backend_name=self._qcloud_backend_name())
                program.metadata = {**program.metadata, "execution_mode": "qcloud_sdk_prepared"}
                return program
            except (ImportError, RuntimeError, ValueError, TypeError, OSError) as exc:
                fallback = self._fallback_allowed("compile")
                self._record_security_event(action="compile", host="qcloud-sdk", exc=exc, trace_id=trace_id, fallback=fallback)
                if not fallback:
                    raise

        try:
            body = self._cloud_post("/compile", {"ir": ir_packet, "backend": self.config.backend_name})
            if body is not None:
                validate_compile_response(body, limits=ValidationLimits(num_qubits=self.config.num_qubits))
                return CompiledProgram(
                    model_id=str(body.get("model_id", ir_packet.get("model_id", "unknown"))),
                    backend_name=str(body.get("backend_name", self.config.backend_name)),
                    operations=list(body.get("operations", [])),
                    metadata={**dict(body.get("metadata", {})), "execution_mode": "cloud"},
                )
        except (HTTPError, URLError, SocketTimeout, TimeoutError, json.JSONDecodeError, TypeError, ValueError) as exc:
            fallback = self._fallback_allowed("compile")
            self._record_security_event(action="compile", host=self._cloud_host(), exc=exc, trace_id=trace_id, fallback=fallback)
            if not fallback:
                raise
        program = translate_ir_to_program(ir_packet, backend_name=self.config.backend_name)
        program.metadata = {**program.metadata, "execution_mode": "local_fallback"}
        return program

    def estimate(self, ir_packet: dict[str, Any], *, trace_id: str | None = None) -> dict[str, Any]:
        if self._qcloud_sdk_enabled():
            try:
                program = translate_ir_to_program(ir_packet, backend_name=self._qcloud_backend_name())
                ops = program.operations
                two_qubit = sum(1 for op in ops if isinstance(op, dict) and str(op.get("gate", "")).lower() in {"cx", "cz", "swap"})
                return {
                    "num_ops": len(ops),
                    "two_qubit_ops": two_qubit,
                    "depth_est": len(ops),
                    "backend": self._qcloud_backend_name(),
                    "execution_mode": "qcloud_sdk_estimate",
                }
            except (ImportError, RuntimeError, ValueError, TypeError, OSError) as exc:
                fallback = self._fallback_allowed("estimate")
                self._record_security_event(action="estimate", host="qcloud-sdk", exc=exc, trace_id=trace_id, fallback=fallback)
                if not fallback:
                    raise

        try:
            body = self._cloud_post("/estimate", {"ir": ir_packet, "backend": self.config.backend_name})
            if body is not None:
                validate_estimate_response(body)
                return body
        except (HTTPError, URLError, SocketTimeout, TimeoutError, json.JSONDecodeError, TypeError, ValueError) as exc:
            fallback = self._fallback_allowed("estimate")
            self._record_security_event(action="estimate", host=self._cloud_host(), exc=exc, trace_id=trace_id, fallback=fallback)
            if not fallback:
                raise
        ops = ir_packet.get("operations", []) if isinstance(ir_packet, dict) else []
        two_qubit = sum(1 for op in ops if isinstance(op, dict) and str(op.get("gate", "")).lower() in {"cx", "cz", "swap"})
        depth_est = len(ops)
        return {"num_ops": len(ops), "two_qubit_ops": two_qubit, "depth_est": depth_est, "backend": self.config.backend_name, "execution_mode": "local_fallback"}

    def run(self, compiled_program: CompiledProgram, *, shots: int = 1024, trace_id: str | None = None,
            wait_for_result: bool = False) -> RunResult:
        if self._qcloud_sdk_enabled() or compiled_program.metadata.get("execution_mode") == "qcloud_sdk_prepared":
            try:
                return self._qcloud_run(compiled_program, shots=shots, wait_for_result=wait_for_result)
            except (ImportError, RuntimeError, ValueError, TypeError, OSError) as exc:
                fallback = self._fallback_allowed("run")
                self._record_security_event(action="run", host="qcloud-sdk", exc=exc, trace_id=trace_id, fallback=fallback)
                if not fallback:
                    raise

        try:
            body = self._cloud_post("/run", {"compiled": {"model_id": compiled_program.model_id, "backend_name": compiled_program.backend_name, "operations": compiled_program.operations, "metadata": compiled_program.metadata}, "shots": shots})
            if body is not None:
                validate_run_response(body, limits=ValidationLimits(num_qubits=self.config.num_qubits))
                return RunResult(
                    model_id=str(body.get("model_id", compiled_program.model_id)),
                    backend_name=str(body.get("backend_name", self.config.backend_name)),
                    counts=dict(body.get("counts", {})),
                    shots=int(body.get("shots", shots)),
                    latency_ms=float(body.get("latency_ms", 0.0)),
                    metadata={**dict(body.get("metadata", {"cloud": True})), "execution_mode": "cloud"},
                )
        except (HTTPError, URLError, SocketTimeout, TimeoutError, json.JSONDecodeError, TypeError, ValueError) as exc:
            fallback = self._fallback_allowed("run")
            self._record_security_event(action="run", host=self._cloud_host(), exc=exc, trace_id=trace_id, fallback=fallback)
            if not fallback:
                raise

        start = time.perf_counter()
        p0 = 0.5 + min(0.2, 0.01 * len(compiled_program.operations))
        c0 = int(shots * p0)
        c1 = shots - c0
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return RunResult(model_id=compiled_program.model_id, backend_name=compiled_program.backend_name, counts={"0": c0, "1": c1}, shots=shots, latency_ms=elapsed_ms, metadata={"simulated": True, "execution_mode": "local_fallback"})
