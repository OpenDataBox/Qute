from __future__ import annotations

import hashlib
import importlib.util
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from typing import Any

from data_plane.quantum.backend import BackendConfig
from data_plane.quantum.executor import QuantumExecutor
from qute.api.query_request import ExecutionPolicy, OptimizationStrategy, QueryRequest
from qute.artifacts.artifact_store import ArtifactStore
from qute.execution.engine import QuteEngine
from qute.quantum.backend.ideal_simulator import IdealSimulatorBackend

from .jobs import JobStore
from .candidate_executor import CandidateExecutor
from .protocol import JobStatus, QDBError
from .relational_ir import RelationalIR, build_relational_ir
from .router import QueryRouter


class QuantumDatabaseService:
    """Versioned sidecar facade. Quantum/TN outputs are candidates, never final SQL rows."""

    def __init__(self, *, state_path: str, backend_config: BackendConfig | None = None, workers: int = 2) -> None:
        self.jobs = JobStore(state_path)
        self.router = QueryRouter(max_qubits=(backend_config or BackendConfig()).num_qubits)
        self.quantum = QuantumExecutor(backend_config=backend_config)
        artifact_path = str(state_path) + ".artifacts.json"
        self.qute = QuteEngine(IdealSimulatorBackend(max_qubits=(backend_config or BackendConfig()).num_qubits),
                               artifact_store=ArtifactStore(artifact_path))
        self.candidate_executor = CandidateExecutor(max_qubits=(backend_config or BackendConfig()).num_qubits)
        self.pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="qdb-job")
        self._futures: dict[str, Any] = {}
        self._lock = threading.RLock()

    def close(self) -> None:
        # Do not leave a worker writing the durable SQLite state after the server has
        # released its resources. Queued work is cancelled; an already-running task is
        # allowed to finish its current safe fallback/record transition.
        with self._lock:
            for future in self._futures.values():
                future.cancel()
        self.pool.shutdown(wait=True, cancel_futures=True)

    def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        handlers = {
            "health": self.health, "explain": self.explain, "candidates": self.candidates,
            "submit": self.submit, "status": self.status, "result": self.result, "cancel": self.cancel,
            "hardware.preflight": self.hardware_preflight,
            "query.execute": self.execute_query, "dataset.register": self.register_dataset,
            "dataset.unregister": self.unregister_dataset, "dataset.begin": self.begin_dataset_upload,
            "dataset.append": self.append_dataset_page, "dataset.commit": self.commit_dataset_upload,
        }
        handler = handlers.get(method)
        if handler is None:
            raise QDBError("METHOD_NOT_FOUND", f"unknown method: {method}")
        return handler(params)

    def health(self, _: dict[str, Any]) -> dict[str, Any]:
        config = self.quantum.adapter.config
        return {"status": "healthy", "backend": config.backend_name, "pid": os.getpid(),
                "hardware_backend": config.qcloud_backend_name, "hardware_configured": bool(config.api_token),
                "hardware_sdk_available": importlib.util.find_spec("pyqpanda3") is not None}

    def hardware_preflight(self, params: dict[str, Any]) -> dict[str, Any]:
        """Perform an explicitly authorized, non-submitting QCloud capability check."""
        config = self.quantum.adapter.config
        if not params.get("allow_hardware"):
            raise QDBError("HARDWARE_NOT_AUTHORIZED", "set allow_hardware=true to request a hardware preflight")
        if not config.api_token:
            raise QDBError("HARDWARE_NOT_CONFIGURED", "ORIGINQC_API_KEY is not configured in the sidecar environment")
        if importlib.util.find_spec("pyqpanda3") is None:
            raise QDBError("HARDWARE_SDK_UNAVAILABLE", "pyqpanda3 is not importable in the sidecar environment", retryable=True)
        ir = params.get("quantum_ir")
        if not isinstance(ir, dict):
            ir = {
                "ir_version": "qdb-preflight-v1", "model_id": "qdb-preflight",
                "operations": [{"gate": "u3", "qubits": [0], "params": [0.0, 0.0, 0.0]},
                               {"gate": "measure", "qubits": [0], "cbit": 0}],
            }
        trace_id = str(params.get("trace_id") or uuid.uuid4())
        try:
            report = self.quantum.execute({"action": "preflight", "payload": {"ir": ir}}, {"trace_id": trace_id})["result"]
            return {"ok": report.ok, "warnings": list(report.warnings), "route_edges": list(report.route_edges),
                    "backend": config.qcloud_backend_name, "trace_id": trace_id}
        except Exception as exc:
            raise QDBError("HARDWARE_PREFLIGHT_FAILED", f"{type(exc).__name__}: {exc}", retryable=True) from exc

    def register_dataset(self, params: dict[str, Any]) -> dict[str, Any]:
        rows = params.get("rows")
        if not isinstance(rows, list) or not all(isinstance(row, dict) and "key" in row and isinstance(row.get("values"), dict) for row in rows):
            raise QDBError("INVALID_DATASET", "rows must contain {key, values} objects")
        return self.jobs.register_dataset(
            relation=str(params.get("relation", "")), snapshot_version=str(params.get("snapshot_version", "")),
            key_column=str(params.get("key_column", "")), artifact_checksum=str(params.get("artifact_checksum", "")), rows=rows,
        )

    def unregister_dataset(self, params: dict[str, Any]) -> dict[str, Any]:
        relation = str(params.get("relation", ""))
        if not relation:
            raise QDBError("INVALID_DATASET", "relation is required")
        return {"relation": relation, "removed": self.jobs.unregister_dataset(relation)}

    def begin_dataset_upload(self, params: dict[str, Any]) -> dict[str, Any]:
        return self.jobs.begin_dataset_upload(
            relation=str(params.get("relation", "")), snapshot_version=str(params.get("snapshot_version", "")),
            key_column=str(params.get("key_column", "")), artifact_checksum=str(params.get("artifact_checksum", "")),
            expected_rows=int(params.get("expected_rows", -1)),
        )

    def append_dataset_page(self, params: dict[str, Any]) -> dict[str, Any]:
        rows = params.get("rows")
        if not isinstance(rows, list):
            raise QDBError("INVALID_DATASET", "rows must be an array")
        return self.jobs.append_dataset_page(upload_id=str(params.get("upload_id", "")), page=int(params.get("page", -1)), rows=rows)

    def commit_dataset_upload(self, params: dict[str, Any]) -> dict[str, Any]:
        return self.jobs.commit_dataset_upload(upload_id=str(params.get("upload_id", "")))

    def explain(self, params: dict[str, Any]) -> dict[str, Any]:
        ir = self._prepare_ir(params)
        decision = self.router.decide(ir, qubits=int(params.get("qubits", 0)), depth=int(params.get("depth", 0)), queue_depth=self._queue_depth())
        return {"ir": ir.as_dict(), "route": decision.as_dict(), "contract": {"candidate_only": True, "postgres_recheck_required": True}}

    def candidates(self, params: dict[str, Any]) -> dict[str, Any]:
        ir = self._prepare_ir(params)
        # The extension may pass pre-indexed [key, {column:value}] records. This deterministic
        # implementation is also the correctness fallback when a quantum result is unavailable.
        rows, dataset = self._candidate_rows(params, ir)
        route = self.router.decide(ir, qubits=int(params.get("qubits", 0)), depth=int(params.get("depth", 0)), queue_depth=self._queue_depth())
        keys: list[Any] = []
        if isinstance(rows, list):
            for item in rows:
                if not isinstance(item, dict) or "key" not in item or not isinstance(item.get("values"), dict):
                    continue
                if all(self._matches(item["values"].get(p.column), p.operator, p.value) for p in ir.predicates):
                    keys.append(item["key"])
        expected_checksum = str(params.get("artifact_checksum", ""))
        complete = bool(
            dataset is not None
            and expected_checksum
            and dataset["artifact_checksum"] == expected_checksum
            and dataset["snapshot_version"] == ir.snapshot_version
            and self._is_pg_scalar_equality_candidate(params, ir, rows)
        )
        return {
            "candidate_keys": keys,
            "route": route.as_dict(),
            "requires_recheck": True,
            "snapshot_version": ir.snapshot_version,
            "candidate_contract": {
                "complete": complete,
                "provenance": "classical_snapshot_filter" if complete else "advisory",
                "candidate_set": "complete_superset" if complete else "unknown",
                "semantic_scope": "pg_builtin_scalar_equality_v1" if complete else "",
                "snapshot_version": dataset["snapshot_version"] if dataset is not None else "",
                "artifact_checksum": dataset["artifact_checksum"] if dataset is not None else "",
            },
        }

    def execute_query(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            policy = ExecutionPolicy(str(params.get("policy", "C3")))
            strategy = OptimizationStrategy(str(params.get("optimization_strategy", "min-cost-under-quality-constraint")))
        except ValueError as exc:
            raise QDBError("INVALID_POLICY", str(exc)) from exc
        rows = params.get("rows", [])
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise QDBError("INVALID_REQUEST", "rows must be an array of objects")
        request = QueryRequest(
            query_id=str(params.get("query_id") or uuid.uuid4()), source=str(params.get("source", "")), rows=rows,
            filters=list(params.get("filters", [])), group_by=list(params.get("group_by", [])),
            aggregate=dict(params.get("aggregate", {"type": "count"})),
            quality_budget=dict(params.get("quality_budget", {})) or QueryRequest.__dataclass_fields__["quality_budget"].default_factory(),
            resource_budget=dict(params.get("resource_budget", {})) or QueryRequest.__dataclass_fields__["resource_budget"].default_factory(),
            data_version=str(params.get("data_version", "v1")), encoding_version=str(params.get("encoding_version", "native-v1")),
            policy=policy, shots=int(params.get("shots", 1024)), random_seed=int(params.get("random_seed", 7)),
            optimization_strategy=strategy,
            force_backend=params.get("force_backend"), metadata=dict(params.get("metadata", {})),
        )
        return self.qute.execute(request).to_dict()

    def submit(self, params: dict[str, Any]) -> dict[str, Any]:
        explanation = self.explain(params)
        trace_id = str(params.get("trace_id") or uuid.uuid4())
        job_id = self.jobs.create(params, backend=str(explanation["route"]["backend"]), trace_id=trace_id)
        future = self.pool.submit(self._run_job, job_id, params)
        with self._lock:
            self._futures[job_id] = future
        timeout_ms = params.get("timeout_ms")
        if params.get("wait") and timeout_ms is not None:
            try:
                future.result(timeout=max(0, int(timeout_ms)) / 1000)
            except TimeoutError:
                return {"job_id": job_id, "status": self.jobs.get(job_id)["status"], "timed_out_waiting": True}
        return {"job_id": job_id, "status": self.jobs.get(job_id)["status"], "trace_id": trace_id}

    def status(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self.jobs.get(str(params.get("job_id", "")))
        return {k: record[k] for k in ("job_id", "status", "backend", "trace_id", "error_code", "error_message", "created_at", "updated_at")}

    def result(self, params: dict[str, Any]) -> dict[str, Any]:
        record = self.jobs.get(str(params.get("job_id", "")))
        if record["status"] != JobStatus.SUCCEEDED:
            raise QDBError("JOB_NOT_COMPLETE", f"job status is {record['status']}", retryable=record["status"] in {JobStatus.QUEUED, JobStatus.RUNNING})
        return {"job_id": record["job_id"], "result": record["result"], "requires_recheck": True}

    def cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        job_id = str(params.get("job_id", ""))
        cancelled = self.jobs.cancel(job_id)
        with self._lock:
            future = self._futures.get(job_id)
        if cancelled and future is not None:
            future.cancel()
        return {"job_id": job_id, "cancelled": cancelled}

    def _run_job(self, job_id: str, params: dict[str, Any]) -> None:
        if self.jobs.get(job_id)["status"] == JobStatus.CANCELLED:
            return
        if not self.jobs.update(job_id, JobStatus.RUNNING, preserve_cancelled=True):
            return
        try:
            hardware_grover_iterations = self._hardware_grover_iterations(params) if params.get("run_qpanda_probe") else None
            result = self.candidates(params)
            rows, _ = self._candidate_rows(params, self._prepare_ir(params))
            # Run a bounded real TN page build and/or ideal Grover-style measurement
            # probe for asynchronous work.  Its samples are telemetry only: candidate
            # keys remain the classical immutable-snapshot superset above.
            result["accelerator"] = self.candidate_executor.execute(
                route=str(result["route"]["backend"]), rows=rows,
                candidate_keys=list(result["candidate_keys"]), shots=int(params.get("shots", 256)),
                hardware_grover_iterations=hardware_grover_iterations,
            )
            if params.get("run_qute_validation"):
                # Qute receives a flattened immutable snapshot and performs an
                # exact C0 validation.  It is deliberately separate from the
                # candidate set: PostgreSQL remains the final SQL authority.
                result["qute_validation"] = self._run_qute_validation(params, self._prepare_ir(params), rows)
            component_trace = self._probe_component_trace(params, result)
            if params.get("run_qpanda_probe") and isinstance(result["accelerator"].get("quantum"), dict):
                probe_ir = result["accelerator"]["quantum"].get("qpanda3_ir")
                if not isinstance(probe_ir, dict):
                    result["accelerator"]["qpanda3"] = {
                        "executed": False,
                        "reason": "hardware_probe_unsupported: requires one marked address across exactly eight rows",
                    }
                else:
                    if self._requires_hardware_authorization() and not params.get("allow_hardware"):
                        result["accelerator"]["qpanda3"] = {
                            "executed": False,
                            "reason": "HARDWARE_NOT_AUTHORIZED: set allow_hardware=true to submit a real-hardware probe",
                        }
                    else:
                        trace_id = self.jobs.get(job_id)["trace_id"]
                        try:
                            preflight = self.quantum.execute({"action": "preflight", "payload": {"ir": probe_ir}}, {"trace_id": trace_id})["result"]
                            if not preflight.ok:
                                raise QDBError("PREFLIGHT_FAILED", "; ".join(preflight.fatal_errors))
                            compiled = self.quantum.execute({"action": "compile", "payload": {"ir": probe_ir}}, {"trace_id": trace_id})["result"]
                            run = self.quantum.execute({"action": "run", "payload": {"compiled": compiled, "shots": int(params.get("shots", 256)),
                                                                                             "wait_for_result": bool(params.get("wait_for_hardware_result", False))}}, {"trace_id": trace_id})["result"]
                            metadata = self._safe_metadata(run.metadata)
                            metadata["execution_components"] = component_trace
                            result["accelerator"]["qpanda3"] = {"executed": True, "counts": run.counts, "shots": run.shots,
                                                                   "metadata": metadata}
                        except Exception as exc:
                            result["accelerator"]["qpanda3"] = {"executed": False, "reason": f"{type(exc).__name__}: {exc}"}
            # Optional hardware IR path. It is never used to bypass PostgreSQL recheck.
            if isinstance(params.get("quantum_ir"), dict) and result["route"]["backend"] == "quantum":
                if self._requires_hardware_authorization() and not params.get("allow_hardware"):
                    result["quantum"] = {"executed": False,
                                         "reason": "HARDWARE_NOT_AUTHORIZED: set allow_hardware=true to submit a real-hardware circuit"}
                else:
                    trace_id = self.jobs.get(job_id)["trace_id"]
                    preflight = self.quantum.execute({"action": "preflight", "payload": {"ir": params["quantum_ir"]}}, {"trace_id": trace_id})
                    if not preflight["result"].ok:
                        raise QDBError("PREFLIGHT_FAILED", "; ".join(preflight["result"].fatal_errors))
                    compiled = self.quantum.execute({"action": "compile", "payload": {"ir": params["quantum_ir"]}}, {"trace_id": trace_id})["result"]
                    run = self.quantum.execute({"action": "run", "payload": {"compiled": compiled, "shots": int(params.get("shots", 1024)),
                                                                                     "wait_for_result": bool(params.get("wait_for_hardware_result", False))}}, {"trace_id": trace_id})["result"]
                    result["quantum"] = {"executed": True, "counts": run.counts, "shots": run.shots,
                                         "metadata": self._safe_metadata(run.metadata)}
            result["result_digest"] = hashlib.sha256(repr(result.get("candidate_keys", [])).encode()).hexdigest()
            self.jobs.update(job_id, JobStatus.SUCCEEDED, result=result, preserve_cancelled=True)
        except QDBError as exc:
            # Cancellation is terminal intent.  A non-interruptible cloud call may
            # fail after cancel() has returned; that late failure must not rewrite
            # the durable cancelled state as failed.
            self.jobs.update(job_id, JobStatus.FAILED, error_code=exc.code, error_message=str(exc), preserve_cancelled=True)
        except Exception as exc:
            self.jobs.update(job_id, JobStatus.FAILED, error_code="EXECUTION_FAILED",
                             error_message=f"{type(exc).__name__}: {exc}", preserve_cancelled=True)

    def _queue_depth(self) -> int:
        with self._lock:
            return sum(1 for future in self._futures.values() if not future.done())

    def _requires_hardware_authorization(self) -> bool:
        """True only when this sidecar would use the QCloud SDK and spend quota."""
        return self.quantum.adapter._qcloud_sdk_enabled()

    @staticmethod
    def _hardware_grover_iterations(params: dict[str, Any]) -> int | None:
        raw = params.get("hardware_grover_iterations")
        if raw is None:
            return None
        if isinstance(raw, bool):
            raise QDBError("INVALID_GROVER_ITERATIONS", "hardware_grover_iterations must be 1 or 2")
        try:
            iterations = int(raw)
        except (TypeError, ValueError) as exc:
            raise QDBError("INVALID_GROVER_ITERATIONS", "hardware_grover_iterations must be 1 or 2") from exc
        if iterations not in {1, 2}:
            raise QDBError("INVALID_GROVER_ITERATIONS", "hardware_grover_iterations must be 1 or 2")
        return iterations

    @staticmethod
    def _probe_component_trace(params: dict[str, Any], result: dict[str, Any]) -> dict[str, str]:
        """Expose which execution subsystems participated in a probe result."""
        accelerator = result.get("accelerator", {})
        quantum = accelerator.get("quantum") if isinstance(accelerator, dict) else None
        return {
            "sidecar": "qdb.server",
            "job_store": "sqlite",
            "query_router": "used",
            "candidate_source": "inline_rows" if isinstance(params.get("rows"), list) and params.get("rows") else "registered_dataset",
            "candidate_filter": "classical_snapshot",
            "ideal_qmeasure": "used" if isinstance(quantum, dict) and quantum.get("executed") else "not_used",
            "tn_page": "used" if isinstance(accelerator, dict) and isinstance(accelerator.get("tn"), dict) and accelerator["tn"].get("executed") else "not_used",
            "qute_engine": "used" if result.get("qute_validation", {}).get("executed") else "not_used",
            "postgres_extension": "used" if params.get("execution_origin") == "postgres_extension" else "not_used",
        }

    def _run_qute_validation(self, params: dict[str, Any], ir: RelationalIR, rows: list[Any]) -> dict[str, Any]:
        """Run Qute's exact C0 contract over the same immutable candidate snapshot.

        This intentionally supports the sidecar's already-parsed conjunctive
        predicate subset only.  Unsupported SQL never becomes an approximate
        result: the validation is recorded as unavailable and PostgreSQL still
        performs its ordinary exact scan/recheck.
        """
        try:
            flattened_rows = [
                {"_qdb_key": item["key"], **item["values"]}
                for item in rows
                if isinstance(item, dict) and "key" in item and isinstance(item.get("values"), dict)
            ]
            if len(flattened_rows) != len(rows):
                return {"executed": False, "reason": "invalid_snapshot_row"}
            qute_result = self.execute_query({
                "query_id": f"qdb-validation-{ir.query_id or uuid.uuid4()}",
                "source": ir.relation or str(params.get("relation", "qdb_snapshot")),
                "rows": flattened_rows,
                "filters": [{"column": predicate.column, "op": predicate.operator, "value": predicate.value}
                            for predicate in ir.predicates],
                "aggregate": {"type": "count"}, "policy": "C0",
                "data_version": ir.snapshot_version or "qdb-snapshot",
                "metadata": {"workload": "qdb_candidate_validation"},
            })
            return {
                "executed": True, "engine": "QuteEngine", "policy": "C0",
                "exact": bool(qute_result.get("exact")), "value": qute_result.get("value"),
                "selected_path": qute_result.get("trace", {}).get("selected_path"),
            }
        except Exception as exc:
            return {"executed": False, "reason": f"{type(exc).__name__}: {exc}"}

    def _prepare_ir(self, params: dict[str, Any]) -> RelationalIR:
        ir = build_relational_ir(params)
        rows, _ = self._candidate_rows(params, ir)
        if ir.estimated_selectivity is None and rows and ir.predicates:
            matching = sum(
                1 for item in rows
                if isinstance(item, dict) and isinstance(item.get("values"), dict)
                and all(self._matches(item["values"].get(p.column), p.operator, p.value) for p in ir.predicates)
            )
            ir.estimated_rows = len(rows)
            ir.estimated_selectivity = matching / len(rows)
        return ir

    def _candidate_rows(self, params: dict[str, Any], ir: RelationalIR) -> tuple[list[Any], dict[str, Any] | None]:
        rows = params.get("rows", [])
        if not isinstance(rows, list):
            raise QDBError("INVALID_REQUEST", "rows must be an array")
        dataset: dict[str, Any] | None = None
        if not rows and ir.relation:
            dataset = self.jobs.get_dataset(ir.relation, snapshot_version=ir.snapshot_version)
            if dataset is None:
                dataset = self.jobs.get_unqualified_dataset(ir.relation, snapshot_version=ir.snapshot_version)
            if dataset is not None:
                rows = dataset["rows"]
        return rows, dataset

    @staticmethod
    def _matches(actual: Any, operator: str, expected: Any) -> bool:
        if isinstance(expected, str) and actual is not None and not isinstance(actual, str):
            try:
                if isinstance(actual, bool):
                    expected = expected.lower() in {"true", "t", "1"}
                elif isinstance(actual, int) and not isinstance(actual, bool):
                    expected = int(expected)
                elif isinstance(actual, float):
                    expected = float(expected)
            except ValueError:
                return False
        if operator == "=": return actual == expected
        if operator in {"!=", "<>"}: return actual != expected
        if operator == "<": return actual is not None and actual < expected
        if operator == "<=": return actual is not None and actual <= expected
        if operator == ">": return actual is not None and actual > expected
        if operator == ">=": return actual is not None and actual >= expected
        return False

    @staticmethod
    def _is_pg_scalar_equality_candidate(params: dict[str, Any], ir: RelationalIR, rows: list[Any]) -> bool:
        """Gate physical filtering behind the small SQL subset we can prove here.

        PostgreSQL sends this marker only after verifying the actual plan contains
        built-in bool/int equality predicates.  This check also makes a direct or
        future client unable to accidentally promote text, collated, numeric, time,
        or range comparisons into a complete candidate superset.
        """
        if params.get("candidate_semantics") != "pg_builtin_scalar_equality_v1" or not ir.predicates:
            return False
        allowed = {"bool", "int2", "int4", "int8"}
        for predicate in ir.predicates:
            if predicate.operator != "=" or getattr(predicate, "scalar_type", None) not in allowed:
                return False
            try:
                if predicate.scalar_type == "bool":
                    value = predicate.value if isinstance(predicate.value, bool) else str(predicate.value).lower() in {"true", "t", "1"}
                    if not isinstance(predicate.value, bool) and str(predicate.value).lower() not in {"true", "false", "t", "f", "1", "0"}:
                        return False
                else:
                    value = int(predicate.value)
            except (TypeError, ValueError):
                return False
            if predicate.scalar_type != "bool" and isinstance(value, bool):
                return False
        # A JSON scalar produced by to_jsonb for this allowed PostgreSQL subset is
        # exact: NULL never compares equal, booleans stay booleans, and integer values
        # stay Python integers.  Refuse malformed snapshot records instead of guessing.
        return all(isinstance(item, dict) and "key" in item and isinstance(item.get("values"), dict) for item in rows)

    @staticmethod
    def _safe_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in metadata.items() if "token" not in k.lower() and "key" not in k.lower()}
