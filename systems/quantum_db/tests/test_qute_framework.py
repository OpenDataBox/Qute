from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from qute.api.query_request import ExecutionPolicy, OptimizationStrategy, QueryRequest
from qute.artifacts.artifact_store import ArtifactStore
from qute.benchmark.runner import run_benchmark
from qute.execution.engine import QuteEngine
from qute.quantum.backend.ideal_simulator import IdealSimulatorBackend
from qute.quantum.backend.noisy_simulator import NoisySimulatorBackend
from qute.quantum.task_model import make_task
from qute.quantum.batching import BatchScheduler
from qute.quantum.tn_adapter import TNPageTaskAdapter
from data_plane.tn.page import TNPage, TNPageMetadata


def request(policy: ExecutionPolicy, **overrides) -> QueryRequest:
    base = QueryRequest(
        "q", "orders", [{"id": i, "amount": float(i + 1), "region": "east" if i % 2 == 0 else "west"} for i in range(64)],
        filters=[{"column": "region", "op": "=", "value": "east"}],
        aggregate={"type": "qexpect", "column": "amount"}, policy=policy, shots=4096,
        quality_budget={"max_error": 0.2, "min_confidence": 0.95, "min_success_probability": 0.7},
    )
    return replace(base, **overrides)


class BackendTests(unittest.TestCase):
    def test_ideal_operator_contract(self) -> None:
        task = make_task("QEXPECT", {"probabilities": {"0": 0.5, "1": 0.5}, "state_values": {"0": -1, "1": 1}},
                         shots=4096, seed=1, quality_budget={"max_error": 0.1}, resource_budget={"max_shots": 5000, "max_qubits": 4, "max_depth": 50})
        result = IdealSimulatorBackend(max_qubits=4).execute(task)
        self.assertEqual(result.backend, "ideal_simulator")
        self.assertEqual(sum(result.histogram.values()), 4096)
        self.assertIsNotNone(result.quality.confidence_interval)

    def test_all_initial_quantum_operators(self) -> None:
        backend = IdealSimulatorBackend(max_qubits=8)
        common = dict(shots=2048, seed=4, quality_budget={"max_error": 0.2},
                      resource_budget={"max_shots": 4096, "max_qubits": 8, "max_depth": 100})
        measured = backend.execute(make_task("QMEASURE", {"probabilities": {"0": 0.75, "1": 0.25}}, **common))
        self.assertAlmostEqual(sum(measured.value.values()), 1.0)
        similar = backend.execute(make_task("QSIMILARITY", {"left": [1.0, 0.0], "right": [1.0, 0.0]}, **common))
        self.assertAlmostEqual(similar.value, 1.0)
        estimated = backend.execute(make_task("QESTIMATE", {"probabilities": {"0": 0.5, "1": 0.5},
                                                               "state_values": {"0": 1.0, "1": 3.0}, "result_scale": 2}, **common))
        self.assertAlmostEqual(estimated.value, 4.0, delta=0.2)

    def test_noisy_feasibility_failure(self) -> None:
        task = make_task("QMEASURE", {"probabilities": {"000": 1.0}, "circuit_depth": 20}, shots=10, seed=1,
                         quality_budget={}, resource_budget={"max_shots": 10, "max_qubits": 1, "max_depth": 5})
        estimate = NoisySimulatorBackend(max_qubits=2, max_depth=10).estimate(task)
        self.assertFalse(estimate.backend_feasible)
        self.assertTrue(estimate.feasibility_reasons)

    def test_compatible_tasks_are_batched_and_amortized(self) -> None:
        backend = IdealSimulatorBackend()
        tasks = [make_task("QEXPECT", {"state_ref": "s", "probabilities": {"0": 0.5, "1": 0.5},
                                       "state_values": {"0": -1, "1": 1}, "observable": f"Z{i}"},
                           shots=100, seed=i, quality_budget={"max_error": 1.0},
                           resource_budget={"max_shots": 100, "max_qubits": 4, "max_depth": 50}) for i in range(3)]
        output = BatchScheduler(backend).execute(tasks)
        self.assertEqual(len(output), 1)
        results, metrics = output[0]
        self.assertEqual(len(results), 3)
        self.assertEqual(metrics.batch_size, 3)
        self.assertGreaterEqual(metrics.amortized_prepare_time_ms, 0.0)
        self.assertGreater(results[0].timings_ms["compile"], 0.0)
        self.assertEqual(results[1].timings_ms["compile"], 0.0)
        self.assertEqual(results[1].timings_ms["prepare"], 0.0)

    def test_tn_page_adapter_binds_data_version(self) -> None:
        page = TNPage(TNPageMetadata(page_id="p", version="data-v1", layout="mps", physical_dims=(2,), bond_dims=(), encoding="fft_topk"), tensors=[])
        adapter = TNPageTaskAdapter()
        task = adapter.to_task(page, data_version="data-v1", target_backend="ideal_simulator", operator="QEXPECT",
                               observable="Z0", shots=100, seed=1, quality_budget={"max_error": 0.2},
                               resource_budget={"max_shots": 100, "max_qubits": 32, "max_depth": 500},
                               probabilities={"0": 0.5, "1": 0.5}, state_values={"0": -1, "1": 1})
        self.assertEqual(task.payload["data_version"], "data-v1")
        with self.assertRaises(ValueError):
            adapter.to_task(page, data_version="data-v2", target_backend="ideal_simulator", operator="QEXPECT",
                            observable="Z0", shots=100, seed=1, quality_budget={},
                            resource_budget={"max_shots": 100})


class EngineTests(unittest.TestCase):
    def test_c0_is_exact_oracle_and_trace_serializes(self) -> None:
        result = QuteEngine(IdealSimulatorBackend()).execute(request(ExecutionPolicy.C0_CLASSICAL))
        payload = result.to_dict()
        json.dumps(payload)
        self.assertTrue(result.exact)
        self.assertEqual(result.trace.selected_path, "classical_exact")
        self.assertIn("e2e_ms", payload["trace"]["timing_breakdown"])

    def test_c1_hybrid_returns_validated_exact(self) -> None:
        result = QuteEngine(IdealSimulatorBackend()).execute(request(ExecutionPolicy.C1_MANUAL_HYBRID))
        self.assertTrue(result.exact)
        self.assertEqual(result.result_type, "validated_exact")
        self.assertFalse(result.trace.fallback_triggered)

    def test_c2_depth_fallback_is_explicit(self) -> None:
        constrained = request(ExecutionPolicy.C2_STATIC, resource_budget={"max_depth": 1, "max_qubits": 32, "max_shots": 10000, "max_latency_ms": 5000, "max_two_qubit_gates": 10000})
        result = QuteEngine(IdealSimulatorBackend()).execute(constrained)
        self.assertTrue(result.exact)
        self.assertTrue(result.trace.fallback_triggered)
        self.assertIn("depth", result.trace.fallback_reason)

    def test_backend_unavailable_never_returns_silent_result(self) -> None:
        result = QuteEngine(NoisySimulatorBackend(available=False)).execute(request(ExecutionPolicy.C1_MANUAL_HYBRID))
        self.assertTrue(result.exact)
        self.assertTrue(result.trace.fallback_triggered)
        self.assertIsNotNone(result.trace.structured_error)

    def test_classical_tn_path_uses_same_result_contract(self) -> None:
        result = QuteEngine(IdealSimulatorBackend()).execute(request(ExecutionPolicy.C3_ADAPTIVE, force_backend="tn"))
        self.assertIn(result.result_type, {"tn_estimate", "fallback_exact"})
        self.assertIn(result.trace.backend, {"classical_tn", "classical_local"})
        self.assertIsNotNone(result.trace.quality_contract.estimated_error)

    def test_c0_c1_c2_c3_agree_within_budget_or_fallback_exact(self) -> None:
        engine = QuteEngine(IdealSimulatorBackend())
        oracle = engine.execute(request(ExecutionPolicy.C0_CLASSICAL)).value
        for policy in ExecutionPolicy:
            result = engine.execute(request(policy))
            if result.exact:
                self.assertEqual(result.value, oracle)
            else:
                error = abs(float(result.value) - float(oracle)) / abs(float(oracle))
                self.assertLessEqual(error, result.quality.error_budget)

    def test_trace_contains_complete_timing_breakdown(self) -> None:
        trace = QuteEngine(IdealSimulatorBackend()).execute(request(ExecutionPolicy.C1_MANUAL_HYBRID)).to_dict()["trace"]
        expected = {"plan_ms", "prepare_ms", "compile_ms", "submit_ms", "queue_ms", "execute_ms",
                    "measure_ms", "postprocess_ms", "validation_ms", "fallback_ms", "e2e_ms"}
        self.assertEqual(set(trace["timing_breakdown"]), expected)

    def test_all_optimizer_strategies_are_explicit_and_safe(self) -> None:
        engine = QuteEngine(IdealSimulatorBackend())
        selected = {}
        for strategy in OptimizationStrategy:
            result = engine.execute(request(ExecutionPolicy.C3_ADAPTIVE, optimization_strategy=strategy))
            selected[strategy] = result.trace.selected_path
            self.assertEqual(result.trace.metadata["optimization_strategy"], strategy.value)
        self.assertEqual(selected[OptimizationStrategy.CLASSICAL_FIRST], "classical_exact")
        self.assertIn(selected[OptimizationStrategy.QUANTUM_FIRST], {"quantum", "classical_exact"})
        self.assertIn(selected[OptimizationStrategy.FALLBACK_SAFE], {"hybrid", "classical_exact"})


class ArtifactAndBenchmarkTests(unittest.TestCase):
    def test_version_change_stales_artifact(self) -> None:
        store = ArtifactStore()
        key = dict(data_source="orders", data_version="v1", encoding_version="e", circuit_version="c", observable="z",
                   backend="ideal", noise_model="none", transpilation_config="default", shots=100)
        artifact, hit = store.get_or_create(**key)
        self.assertFalse(hit)
        self.assertEqual(store.invalidate_data_version("orders", "v2"), 1)
        self.assertEqual(artifact.state, "stale")
        _, hit = store.get_or_create(**key)
        self.assertFalse(hit)

    def test_invalidation_is_scoped_to_authoritative_source(self) -> None:
        store = ArtifactStore()
        common = dict(data_version="v1", encoding_version="e", circuit_version="c", observable="z",
                      backend="ideal", noise_model="none", transpilation_config="default", shots=100)
        orders, _ = store.get_or_create(data_source="orders", **common)
        customers, _ = store.get_or_create(data_source="customers", **common)
        self.assertEqual(store.invalidate_data_version("orders", "v2"), 1)
        self.assertEqual(orders.state, "stale")
        self.assertIn(customers.state, {"cached", "reused"})

    def test_engine_automatically_invalidates_previous_data_version(self) -> None:
        store = ArtifactStore()
        engine = QuteEngine(IdealSimulatorBackend(), artifact_store=store)
        engine.execute(request(ExecutionPolicy.C1_MANUAL_HYBRID, source="orders", data_version="v1"))
        result = engine.execute(request(ExecutionPolicy.C0_CLASSICAL, source="orders", data_version="v2"))
        self.assertGreaterEqual(result.trace.metadata["invalidated_artifacts"], 1)

    def test_smoke_benchmark_persists_required_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            metrics = run_benchmark({"seed": 3, "dataset_size": 64, "warm_repetitions": 2, "repetitions": 2,
                                     "backend": {"type": "ideal", "max_qubits": 32, "max_depth": 500}}, directory)
            self.assertTrue(metrics)
            for name in ("config.json", "dataset_metadata.json", "artifacts.json", "execution.log.jsonl", "raw_traces.jsonl", "metrics.csv", "summary.json", "calibration.json", "batch_metrics.json", "tn_ablation_assessment.json", "report.md"):
                self.assertTrue((Path(directory) / name).exists(), name)
            self.assertEqual(len(list((Path(directory) / "plots").glob("*.svg"))), 8)
            self.assertTrue(any(row["fallback_triggered"] for row in metrics))
            self.assertTrue(all("e2e_ms" in row for row in metrics))
            summary = json.loads((Path(directory) / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(all("ci95_e2e_ms" in group for group in summary.values()))


if __name__ == "__main__":
    unittest.main()
