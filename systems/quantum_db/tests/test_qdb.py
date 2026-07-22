from __future__ import annotations

import tempfile
import time
import unittest
import cmath
import math
from pathlib import Path

from qdb.protocol import JobStatus, QDBError
from data_plane.quantum.backend import BackendConfig
from data_plane.quantum.adapter import Qpanda3Adapter
from qdb.relational_ir import build_relational_ir, parse_hint
from qdb.router import QueryRouter
from qdb.service import QuantumDatabaseService
from qdb.candidate_executor import CandidateExecutor


class RelationalIRTests(unittest.TestCase):
    def test_hints(self) -> None:
        self.assertEqual(parse_hint("/*+ QDB_QUANTUM */ SELECT 1"), ("quantum", None))
        self.assertEqual(parse_hint("/*+ QDB_TN */ /*+ QDB_SYNC(timeout_ms=25) */ SELECT 1"), ("tn", 25))

    def test_route_limits_override_forced_quantum(self) -> None:
        ir = build_relational_ir({"sql": "/*+ QDB_QUANTUM */ select * from t", "predicates": [{"column": "x", "value": 1}]})
        self.assertEqual(QueryRouter(max_qubits=4).decide(ir, qubits=5).backend, "classical")

    def test_hybrid_route(self) -> None:
        ir = build_relational_ir({"sql": "select * from t", "estimated_selectivity": 0.3,
                                  "predicates": [{"column": "x", "value": 1}, {"column": "y", "value": 2}]})
        self.assertEqual(QueryRouter().decide(ir).backend, "hybrid")

    def test_sql_metadata_is_inferred_for_simple_conjunctive_filter(self) -> None:
        ir = build_relational_ir({"sql": "/*+ QDB_TN */ SELECT count(*) FROM public.orders WHERE region = 'east' AND amount >= 10 GROUP BY region"})
        self.assertEqual(ir.relation, "public.orders")
        self.assertEqual([(p.column, p.operator, p.value) for p in ir.predicates], [("region", "=", "east"), ("amount", ">=", 10)])
        self.assertEqual(ir.hint, "tn")
        self.assertEqual(ir.aggregates, ["count", "group_by"])

    def test_unsupported_or_clause_is_not_partially_inferred(self) -> None:
        ir = build_relational_ir({"sql": "SELECT * FROM t WHERE value = 1 OR value = 2"})
        self.assertEqual(ir.predicates, [])


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.service = QuantumDatabaseService(state_path=Path(self.temp.name) / "jobs.sqlite3")

    def tearDown(self) -> None:
        self.service.close()
        self.temp.cleanup()

    def test_candidates_require_recheck(self) -> None:
        result = self.service.candidates({
            "sql": "select * from t where value = 10", "relation": "t", "snapshot_version": "1",
            "estimated_selectivity": 0.1, "predicates": [{"column": "value", "value": 10}],
            "rows": [{"key": 1, "values": {"value": 10}}, {"key": 2, "values": {"value": 20}}],
        })
        self.assertEqual(result["candidate_keys"], [1])
        self.assertTrue(result["requires_recheck"])
        self.assertFalse(result["candidate_contract"]["complete"])

    def test_candidates_estimate_selectivity_from_registered_snapshot_rows(self) -> None:
        result = self.service.candidates({
            "sql": "SELECT * FROM t WHERE value = 10", "rows": [
                {"key": key, "values": {"value": 10 if key == 1 else 20}} for key in range(1, 11)
            ],
        })
        self.assertEqual(result["candidate_keys"], [1])
        self.assertEqual(result["route"]["backend"], "quantum")

    def test_explain_and_submit_share_automatic_route(self) -> None:
        params = {
            "sql": "SELECT * FROM t WHERE value = 10",
            "rows": [{"key": key, "values": {"value": 10 if key == 1 else 20}} for key in range(1, 11)],
        }
        self.assertEqual(self.service.explain(params)["route"]["backend"], "quantum")
        submitted = self.service.submit(params)
        self.assertIn(submitted["status"], {JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.SUCCEEDED})

    def test_registered_snapshot_can_supply_candidate_rows(self) -> None:
        self.service.dispatch("dataset.register", {
            "relation": "public.t", "snapshot_version": "v1", "key_column": "id",
            "artifact_checksum": "a" * 32,
            "rows": [{"key": key, "values": {"value": 10 if key == 1 else 20}} for key in range(1, 11)],
        })
        result = self.service.candidates({
            "sql": "SELECT * FROM public.t WHERE value = 10", "snapshot_version": "v1", "artifact_checksum": "a" * 32,
            "candidate_semantics": "pg_builtin_scalar_equality_v1",
            "predicates": [{"column": "value", "operator": "=", "value": "10", "scalar_type": "int4"}],
        })
        self.assertEqual(result["candidate_keys"], [1])
        self.assertEqual(result["route"]["backend"], "quantum")
        self.assertTrue(result["candidate_contract"]["complete"])
        self.assertEqual(result["candidate_contract"]["candidate_set"], "complete_superset")

    def test_unqualified_sql_relation_resolves_one_registered_schema_snapshot(self) -> None:
        self.service.register_dataset({
            "relation": "public.orders", "snapshot_version": "v1", "key_column": "id",
            "artifact_checksum": "0123456789abcdef0123456789abcdef",
            "rows": [{"key": 1, "values": {"amount": 10}}, {"key": 2, "values": {"amount": 20}}],
        })
        result = self.service.candidates({
            "sql": "SELECT * FROM orders WHERE amount = 10", "snapshot_version": "v1",
        })
        self.assertEqual(result["candidate_keys"], [1])

    def test_unqualified_sql_relation_does_not_guess_between_schemas(self) -> None:
        for relation in ("public.orders", "audit.orders"):
            self.service.register_dataset({
                "relation": relation, "snapshot_version": "v1", "key_column": "id",
                "artifact_checksum": "0123456789abcdef0123456789abcdef",
                "rows": [{"key": 1, "values": {"amount": 10}}],
            })
        result = self.service.candidates({"sql": "SELECT * FROM orders WHERE amount = 10", "snapshot_version": "v1"})
        self.assertEqual(result["candidate_keys"], [])

    def test_snapshot_mismatch_is_rejected_before_candidate_use(self) -> None:
        self.service.dispatch("dataset.register", {
            "relation": "public.t", "snapshot_version": "v1", "key_column": "id", "artifact_checksum": "a" * 32, "rows": [],
        })
        with self.assertRaisesRegex(QDBError, "does not match"):
            self.service.candidates({"sql": "SELECT * FROM public.t WHERE value = 10", "snapshot_version": "v2"})

    def test_checksum_mismatch_never_claims_complete_candidate_set(self) -> None:
        self.service.dispatch("dataset.register", {
            "relation": "public.t", "snapshot_version": "v1", "key_column": "id", "artifact_checksum": "a" * 32,
            "rows": [{"key": 1, "values": {"value": 10}}],
        })
        result = self.service.candidates({
            "sql": "SELECT * FROM public.t WHERE value = 10", "snapshot_version": "v1", "artifact_checksum": "b" * 32,
        })
        self.assertEqual(result["candidate_keys"], [1])
        self.assertFalse(result["candidate_contract"]["complete"])

    def test_dataset_registration_requires_a_checksum(self) -> None:
        with self.assertRaisesRegex(QDBError, "artifact_checksum"):
            self.service.dispatch("dataset.register", {
                "relation": "public.t", "snapshot_version": "v1", "key_column": "id", "rows": [],
            })

    def test_dataset_registration_rejects_noncanonical_checksum(self) -> None:
        with self.assertRaisesRegex(QDBError, "MD5"):
            self.service.dispatch("dataset.register", {
                "relation": "public.t", "snapshot_version": "v1", "key_column": "id",
                "artifact_checksum": "not-a-digest", "rows": [],
            })

    def test_dataset_pages_are_atomic_and_ordered(self) -> None:
        begin = self.service.dispatch("dataset.begin", {
            "relation": "public.paged", "snapshot_version": "v1", "key_column": "id",
            "artifact_checksum": "c" * 32, "expected_rows": 3,
        })
        upload_id = begin["upload_id"]
        self.service.dispatch("dataset.append", {"upload_id": upload_id, "page": 0,
                                                  "rows": [{"key": 2, "values": {"value": 20}}]})
        self.assertIsNone(self.service.jobs.get_dataset("public.paged"))
        with self.assertRaisesRegex(QDBError, "expected page 1"):
            self.service.dispatch("dataset.append", {"upload_id": upload_id, "page": 2, "rows": []})
        self.service.dispatch("dataset.append", {"upload_id": upload_id, "page": 1, "rows": [
            {"key": 1, "values": {"value": 10}}, {"key": 3, "values": {"value": 30}},
        ]})
        self.service.dispatch("dataset.commit", {"upload_id": upload_id})
        dataset = self.service.jobs.get_dataset("public.paged", snapshot_version="v1")
        self.assertEqual([row["key"] for row in dataset["rows"]], [2, 1, 3])

    def test_only_pg_scalar_equality_can_activate_complete_contract(self) -> None:
        self.service.dispatch("dataset.register", {
            "relation": "public.t", "snapshot_version": "v1", "key_column": "id", "artifact_checksum": "a" * 32,
            "rows": [{"key": 1, "values": {"value": "east"}}],
        })
        result = self.service.candidates({
            "sql": "SELECT * FROM public.t WHERE value = 'east'", "snapshot_version": "v1", "artifact_checksum": "a" * 32,
            "candidate_semantics": "pg_builtin_scalar_equality_v1",
            "predicates": [{"column": "value", "operator": "=", "value": "east", "scalar_type": "text"}],
        })
        self.assertFalse(result["candidate_contract"]["complete"])

    def test_postgresql_textual_constants_match_typed_snapshot_values(self) -> None:
        result = self.service.candidates({
            "sql": "SELECT * FROM t", "predicates": [{"column": "value", "operator": ">=", "value": "10"}],
            "rows": [{"key": 1, "values": {"value": 10}}, {"key": 2, "values": {"value": 5}}],
        })
        self.assertEqual(result["candidate_keys"], [1])

    def test_async_job(self) -> None:
        submitted = self.service.submit({"sql": "select * from t", "rows": []})
        for _ in range(100):
            state = self.service.status({"job_id": submitted["job_id"]})
            if state["status"] in {JobStatus.SUCCEEDED, JobStatus.FAILED}:
                break
            time.sleep(0.01)
        self.assertEqual(state["status"], JobStatus.SUCCEEDED)
        self.assertTrue(self.service.result({"job_id": submitted["job_id"]})["requires_recheck"])

    def test_async_quantum_and_tn_probes_are_advisory(self) -> None:
        rows = [{"key": key, "values": {"value": 10 if key == 1 else 20}} for key in range(1, 9)]
        quantum = self.service.submit({"sql": "SELECT * FROM t WHERE value = 10", "rows": rows,
                                       "run_qpanda_probe": True, "wait": True, "timeout_ms": 2_000})
        quantum_result = self.service.result({"job_id": quantum["job_id"]})["result"]
        self.assertTrue(quantum_result["accelerator"]["advisory_only"])
        self.assertTrue(quantum_result["accelerator"]["quantum"]["executed"])
        self.assertEqual(quantum_result["accelerator"]["quantum"]["operator"], "QMEASURE")
        self.assertTrue(quantum_result["accelerator"]["qpanda3"]["executed"])
        tn = self.service.submit({"sql": "/*+ QDB_TN */ SELECT * FROM t WHERE value = 10", "rows": rows, "wait": True, "timeout_ms": 2_000})
        tn_result = self.service.result({"job_id": tn["job_id"]})["result"]
        self.assertTrue(tn_result["accelerator"]["tn"]["executed"])
        self.assertEqual(tn_result["accelerator"]["tn"]["engine"], "TNCompute.fit_mps_from_samples")

    def test_hybrid_hint_runs_tn_quantum_and_optional_qute_validation(self) -> None:
        rows = [{"key": key, "values": {"flag": key == 0, "bucket": "target" if key == 0 else "other"}}
                for key in range(8)]
        submitted = self.service.submit({
            "sql": "/*+ QDB_HYBRID */ SELECT * FROM t WHERE flag = true AND bucket = 'target'",
            "rows": rows, "run_qute_validation": True, "wait": True, "timeout_ms": 2_000,
        })
        result = self.service.result({"job_id": submitted["job_id"]})["result"]
        self.assertEqual(result["route"]["backend"], "hybrid")
        self.assertTrue(result["accelerator"]["tn"]["executed"])
        self.assertTrue(result["accelerator"]["quantum"]["executed"])
        self.assertTrue(result["qute_validation"]["executed"])
        self.assertTrue(result["qute_validation"]["exact"])
        self.assertEqual(result["qute_validation"]["value"], 1)
        trace = self.service._probe_component_trace({"rows": rows, "execution_origin": "postgres_extension"}, result)
        self.assertEqual(trace["tn_page"], "used")
        self.assertEqual(trace["qute_engine"], "used")
        self.assertEqual(trace["postgres_extension"], "used")

    def test_three_qubit_hardware_probe_implements_grover_amplification(self) -> None:
        ir = CandidateExecutor._qpanda3_ir(width=3, amplification=2, marked_addresses=[0])
        self.assertIsNotNone(ir)
        assert ir is not None
        self.assertEqual(ir["probe_contract"], "grover-oracle-diffuser-v1")
        self.assertEqual({op["gate"] for op in ir["operations"]}, {"u3", "cz", "measure"})
        state = [1 + 0j] + [0j] * 7
        for op in ir["operations"]:
            if op["gate"] == "measure":
                continue
            if op["gate"] == "cz":
                first, second = op["qubits"]
                for index in range(8):
                    if ((index >> first) & 1) and ((index >> second) & 1):
                        state[index] *= -1
                continue
            qubit = op["qubits"][0]
            theta, phi, lam = op["params"]
            matrix = ((math.cos(theta / 2), -cmath.exp(1j * lam) * math.sin(theta / 2)),
                      (cmath.exp(1j * phi) * math.sin(theta / 2), cmath.exp(1j * (phi + lam)) * math.cos(theta / 2)))
            for base in range(8):
                if (base >> qubit) & 1:
                    continue
                pair = base | (1 << qubit)
                zero, one = state[base], state[pair]
                state[base] = matrix[0][0] * zero + matrix[0][1] * one
                state[pair] = matrix[1][0] * zero + matrix[1][1] * one
        self.assertGreater(abs(state[0]) ** 2, 0.94)
        self.assertAlmostEqual(sum(abs(value) ** 2 for value in state), 1.0, places=10)

    def test_grover_probe_iteration_controls_ideal_distribution_and_gate_budget(self) -> None:
        rows = [{"key": index, "values": {"flag": index == 0}} for index in range(8)]
        one = CandidateExecutor(max_qubits=3).execute(route="quantum", rows=rows, candidate_keys=[0], shots=64,
                                                       hardware_grover_iterations=1)["quantum"]
        two = CandidateExecutor(max_qubits=3).execute(route="quantum", rows=rows, candidate_keys=[0], shots=64,
                                                       hardware_grover_iterations=2)["quantum"]
        self.assertAlmostEqual(one["ideal_marked_probability"], 0.78125)
        self.assertAlmostEqual(two["ideal_marked_probability"], 0.9453125)
        self.assertEqual(one["qpanda3_ir"]["two_qubit_gate_count"], 12)
        self.assertEqual(two["qpanda3_ir"]["two_qubit_gate_count"], 24)

    def test_probe_component_trace_identifies_inline_quantum_only_path(self) -> None:
        trace = self.service._probe_component_trace({"rows": [{"key": 0, "values": {}}]}, {
            "accelerator": {"quantum": {"executed": True}},
        })
        self.assertEqual(trace["candidate_source"], "inline_rows")
        self.assertEqual(trace["ideal_qmeasure"], "used")
        self.assertEqual(trace["tn_page"], "not_used")
        self.assertEqual(trace["postgres_extension"], "not_used")

    def test_registered_snapshot_can_drive_the_hardware_probe_shape(self) -> None:
        rows = [{"key": index, "values": {"flag": index == 0}} for index in range(8)]
        self.service.register_dataset({
            "relation": "qdb_probe", "snapshot_version": "probe-v1", "key_column": "id",
            "artifact_checksum": "0123456789abcdef0123456789abcdef", "rows": rows,
        })
        submitted = self.service.submit({
            "sql": "/*+ QDB_QUANTUM */ SELECT * FROM qdb_probe WHERE flag = true", "snapshot_version": "probe-v1",
            "run_qpanda_probe": True, "wait": True, "timeout_ms": 2_000,
        })
        result = self.service.result({"job_id": submitted["job_id"]})["result"]
        self.assertEqual(result["candidate_keys"], [0])
        self.assertEqual(result["accelerator"]["quantum"]["qpanda3_ir"]["expected_marked_state"], "0x0")
        self.assertEqual(result["accelerator"]["qpanda3"]["metadata"]["execution_components"]["candidate_source"], "registered_dataset")

    def test_invalid_hardware_grover_iterations_fail_before_execution(self) -> None:
        submitted = self.service.submit({
            "sql": "/*+ QDB_QUANTUM */ SELECT * FROM t WHERE value = 10",
            "rows": [{"key": index, "values": {"value": 10 if index == 0 else 20}} for index in range(8)],
            "run_qpanda_probe": True, "hardware_grover_iterations": 3, "wait": True, "timeout_ms": 2_000,
        })
        state = self.service.status({"job_id": submitted["job_id"]})
        self.assertEqual(state["status"], JobStatus.FAILED)
        self.assertEqual(state["error_code"], "INVALID_GROVER_ITERATIONS")

    def test_real_hardware_probe_requires_explicit_authorization(self) -> None:
        hardware = QuantumDatabaseService(state_path=Path(self.temp.name) / "hardware-jobs.sqlite3",
                                          backend_config=BackendConfig(api_token="configured-token"))
        try:
            submitted = hardware.submit({
                "sql": "/*+ QDB_QUANTUM */ SELECT * FROM t WHERE value = 10",
                "rows": [{"key": key, "values": {"value": 10 if key == 0 else 20}} for key in range(8)],
                "run_qpanda_probe": True,
                "wait": True, "timeout_ms": 2_000,
            })
            result = hardware.result({"job_id": submitted["job_id"]})["result"]
            self.assertFalse(result["accelerator"]["qpanda3"]["executed"])
            self.assertIn("HARDWARE_NOT_AUTHORIZED", result["accelerator"]["qpanda3"]["reason"])
        finally:
            hardware.close()

    def test_explicit_quantum_ir_requires_hardware_authorization(self) -> None:
        hardware = QuantumDatabaseService(state_path=Path(self.temp.name) / "hardware-ir-jobs.sqlite3",
                                          backend_config=BackendConfig(api_token="configured-token"))
        try:
            submitted = hardware.submit({
                "sql": "/*+ QDB_QUANTUM */ SELECT * FROM t WHERE value = 10",
                "rows": [{"key": 1, "values": {"value": 10}}],
                "quantum_ir": {"model_id": "probe", "operations": []},
                "wait": True, "timeout_ms": 2_000,
            })
            result = hardware.result({"job_id": submitted["job_id"]})["result"]
            self.assertFalse(result["quantum"]["executed"])
            self.assertIn("HARDWARE_NOT_AUTHORIZED", result["quantum"]["reason"])
        finally:
            hardware.close()

    def test_cancelled_job_is_not_overwritten_by_late_execution_failure(self) -> None:
        job_id = self.service.jobs.create({"sql": "SELECT 1"}, backend="quantum", trace_id="trace")
        original_candidates = self.service.candidates

        def cancel_then_fail(_: dict) -> dict:
            self.service.jobs.cancel(job_id)
            raise QDBError("BACKEND_TIMEOUT", "late provider failure", retryable=True)

        self.service.candidates = cancel_then_fail  # type: ignore[method-assign]
        try:
            self.service._run_job(job_id, {"sql": "SELECT 1"})
        finally:
            self.service.candidates = original_candidates  # type: ignore[method-assign]
        self.assertEqual(self.service.jobs.get(job_id)["status"], JobStatus.CANCELLED)

    def test_conditional_job_update_cannot_overwrite_cancelled_state(self) -> None:
        job_id = self.service.jobs.create({"sql": "SELECT 1"}, backend="classical", trace_id="trace")
        self.assertTrue(self.service.jobs.cancel(job_id))
        self.assertFalse(self.service.jobs.update(job_id, JobStatus.FAILED, error_code="LATE", preserve_cancelled=True))
        self.assertEqual(self.service.jobs.get(job_id)["status"], JobStatus.CANCELLED)

    def test_unknown_job(self) -> None:
        with self.assertRaises(QDBError):
            self.service.status({"job_id": "missing"})

    def test_hardware_preflight_requires_explicit_authorization_and_configured_token(self) -> None:
        with self.assertRaisesRegex(QDBError, "allow_hardware"):
            self.service.dispatch("hardware.preflight", {})
        with self.assertRaisesRegex(QDBError, "ORIGINQC_API_KEY"):
            self.service.dispatch("hardware.preflight", {"allow_hardware": True})
        health = self.service.health({})
        self.assertFalse(health["hardware_configured"])
        self.assertFalse(health["hardware_sdk_available"])
        configured = QuantumDatabaseService(state_path=Path(self.temp.name) / "hardware.sqlite3",
                                            backend_config=BackendConfig(api_token="test-token"))
        try:
            with self.assertRaisesRegex(QDBError, "pyqpanda3"):
                configured.dispatch("hardware.preflight", {"allow_hardware": True})
        finally:
            configured.close()

    def test_qcloud_count_parser_uses_fallback_accessors(self) -> None:
        class Result:
            def get_counts(self, **kwargs): return {}
            def get_counts_list(self): return [{"00": 2}, {"00": 1, "11": 3}]
            def origin_data(self): return "raw-provider-payload"
        counts, source = Qpanda3Adapter._extract_qcloud_counts(Result())
        self.assertEqual(counts, {"00": 3, "11": 3})
        self.assertEqual(source, "counts_list")

    def test_qcloud_count_parser_reads_documented_raw_prob_count(self) -> None:
        class Result:
            def get_counts(self, **kwargs): return {}
            def get_counts_list(self): return []
            def prob_count_raw(self): return '{"probCount":"{\\\"0\\\": 61, \\\"1\\\": 3}"}'
            def origin_data(self): return "raw-provider-payload"
        counts, source = Qpanda3Adapter._extract_qcloud_counts(Result())
        self.assertEqual(counts, {"0": 61, "1": 3})
        self.assertEqual(source, "prob_count_raw")

    def test_qcloud_raw_count_parser_rejects_probability_maps(self) -> None:
        self.assertEqual(Qpanda3Adapter._parse_qcloud_prob_count('{"0": 0.5, "1": 0.5}'), {})

    def test_qcloud_result_diagnostics_are_bounded(self) -> None:
        class Result:
            def error_message(self): return "provider-error"
            def measure_qubits(self): return "q[0],q[1]"
        self.assertEqual(Qpanda3Adapter._qcloud_result_diagnostics(Result()),
                         {"provider_error": "provider-error", "measure_qubits": "q[0],q[1]"})

    def test_qcloud_result_requests_optional_count_fields(self) -> None:
        class Job:
            def __init__(self): self.keys = None
            def result(self, *, keys):
                self.keys = keys
                return "result"
        job = Job()
        self.assertEqual(Qpanda3Adapter._qcloud_result_with_counts(job), "result")
        self.assertEqual(job.keys, ["probCount", "measureQubits"])

    def test_qcloud_result_falls_back_only_for_unsupported_optional_keys(self) -> None:
        class LegacyJob:
            def __init__(self): self.calls = 0
            def result(self, **kwargs):
                self.calls += 1
                if kwargs:
                    raise RuntimeError("unknown result key probCount")
                return "default-result"
        job = LegacyJob()
        self.assertEqual(Qpanda3Adapter._qcloud_result_with_counts(job), "default-result")
        self.assertEqual(job.calls, 2)

    def test_query_execute_uses_qute_contract(self) -> None:
        result = self.service.dispatch("query.execute", {
            "query_id": "rpc-q", "source": "t", "rows": [{"id": 1, "value": 3}, {"id": 2, "value": 4}],
            "filters": [{"column": "value", "op": ">", "value": 3}], "aggregate": {"type": "count"}, "policy": "C0",
        })
        self.assertTrue(result["exact"])
        self.assertEqual(result["value"], 1)
        self.assertIn("timing_breakdown", result["trace"])


if __name__ == "__main__":
    unittest.main()
