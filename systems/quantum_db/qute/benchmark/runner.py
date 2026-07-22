from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from qute.artifacts.artifact_store import ArtifactStore
from qute.execution.engine import QuteEngine
from qute.quantum.backend.ideal_simulator import IdealSimulatorBackend
from qute.quantum.backend.noisy_simulator import NoisySimulatorBackend
from qute.quantum.batching import BatchScheduler, metrics_to_dict
from qute.quantum.task_model import make_task
from qute.structured_log import StructuredLogger

from .reporting import flatten, write_outputs
from .workloads import all_policies, cold_workload, failure_workload, strategy_workloads, sweep_workloads, warm_workload


def run_benchmark(config: dict[str, Any], output_dir: str | Path) -> list[dict[str, Any]]:
    output = Path(output_dir)
    backend_cfg = config.get("backend", {})
    if backend_cfg.get("type", "ideal") == "noisy":
        backend = NoisySimulatorBackend(depolarizing_probability=float(backend_cfg.get("depolarizing_probability", 0.02)),
                                        max_qubits=int(backend_cfg.get("max_qubits", 32)), max_depth=int(backend_cfg.get("max_depth", 500)),
                                        available=bool(backend_cfg.get("available", True)))
    else:
        backend = IdealSimulatorBackend(max_qubits=int(backend_cfg.get("max_qubits", 32)), max_depth=int(backend_cfg.get("max_depth", 10_000)))
    engine = QuteEngine(backend, artifact_store=ArtifactStore(output / "artifacts.json"),
                        logger=StructuredLogger(output / "execution.log.jsonl"))
    seed, size = int(config.get("seed", 7)), int(config.get("dataset_size", 2000))
    requests = []
    for request in cold_workload(size, seed): requests.extend(all_policies(request))
    requests.extend(warm_workload(max(size, 5000), int(config.get("warm_repetitions", 4)), seed))
    requests.extend(failure_workload(size, seed))
    if bool(config.get("include_sweeps", True)):
        requests.extend(sweep_workloads(max(size, 5000), seed))
        requests.extend(strategy_workloads(max(size, 5000), seed))
    raw, metrics = [], []
    repetitions = max(1, int(config.get("repetitions", 1)))
    for request in requests:
        for repetition in range(repetitions):
            repeated = replace(request, query_id=f"{request.query_id}-r{repetition}" if repetitions > 1 else request.query_id,
                               random_seed=request.random_seed + repetition)
            result = engine.execute(repeated).to_dict()
            raw.append(result); metrics.append(flatten(result, len(repeated.rows)))
    persisted_config = dict(config) | {"software_versions": {"python": sys.version, "platform": platform.platform()},
                                      "backend_metadata": backend.metadata().__dict__ if hasattr(backend.metadata(), "__dict__") else {name: getattr(backend.metadata(), name) for name in backend.metadata().__slots__}}
    write_outputs(output, persisted_config, raw, metrics)
    probabilities = {"00": 0.4, "01": 0.3, "10": 0.2, "11": 0.1}
    tasks = [make_task("QEXPECT", {"state_ref": "benchmark-shared-state", "probabilities": probabilities,
                                    "state_values": {"00": -1.0, "01": -0.5, "10": 0.5, "11": 1.0},
                                    "observable": f"Z{index}"}, shots=1024, seed=seed + index,
                       quality_budget={"max_error": 0.2, "min_confidence": 0.95, "min_success_probability": 0.7},
                       resource_budget={"max_depth": 500, "max_qubits": 32, "max_shots": 10000, "max_latency_ms": 5000})
             for index in range(4)]
    queued_at = time.perf_counter()
    batch_output = BatchScheduler(backend, max_batch_size=int(config.get("max_batch_size", 8))).execute(tasks, queued_at=queued_at)
    (output / "batch_metrics.json").write_text(json.dumps([metrics_to_dict(batch_metrics) for _, batch_metrics in batch_output], indent=2, sort_keys=True), encoding="utf-8")
    return metrics


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run reproducible Qute C0-C3 benchmark")
    parser.add_argument("--config", default="qute/benchmark/configs/smoke.json")
    parser.add_argument("--output", default="outputs/qute_smoke")
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    run_benchmark(config, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
