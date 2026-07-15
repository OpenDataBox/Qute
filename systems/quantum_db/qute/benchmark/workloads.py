from __future__ import annotations

import random
from dataclasses import replace

from qute.api.query_request import ExecutionPolicy, OptimizationStrategy, QueryRequest


def dataset(size: int, seed: int) -> list[dict[str, float | int | str]]:
    rng = random.Random(seed)
    regions = ("east", "west", "north", "south")
    return [{"id": i, "region": regions[i % 4], "category": f"c{i % 8}", "amount": 10 + rng.random() * 90} for i in range(size)]


def cold_workload(size: int = 2000, seed: int = 7) -> list[QueryRequest]:
    rows = dataset(size, seed)
    return [QueryRequest("cold-q1", "orders", rows, filters=[{"column": "region", "op": "=", "value": "east"}],
                         aggregate={"type": "qexpect", "column": "amount", "observable": "amount_mean"},
                         policy=ExecutionPolicy.C3_ADAPTIVE, random_seed=seed, data_version="cold-v1",
                         metadata={"workload": "cold", "transpilation_config": "cold"})]


def warm_workload(size: int = 5000, repetitions: int = 4, seed: int = 7) -> list[QueryRequest]:
    rows = dataset(size, seed)
    base = QueryRequest("warm-q0", "orders", rows, filters=[{"column": "region", "op": "=", "value": "east"}],
                        aggregate={"type": "qexpect", "column": "amount", "observable": "amount_mean"},
                        quality_budget={"max_error": 0.08, "min_confidence": 0.95, "min_success_probability": 0.7},
                        policy=ExecutionPolicy.C3_ADAPTIVE, shots=4096, random_seed=seed,
                        data_version="warm-v1", metadata={"workload": "warm"})
    return [replace(base, query_id=f"warm-q{index}",
                    policy=ExecutionPolicy.C1_MANUAL_HYBRID if index == 0 else ExecutionPolicy.C3_ADAPTIVE)
            for index in range(repetitions)]


def failure_workload(size: int = 1000, seed: int = 7) -> list[QueryRequest]:
    rows = dataset(size, seed)
    return [
        QueryRequest("failure-depth", "orders", rows, aggregate={"type": "qexpect", "column": "amount"},
                     policy=ExecutionPolicy.C2_STATIC, resource_budget={"max_depth": 1, "max_qubits": 32, "max_shots": 10000, "max_latency_ms": 5000, "max_two_qubit_gates": 10000}, random_seed=seed),
        QueryRequest("failure-quality", "orders", rows, aggregate={"type": "qexpect", "column": "amount"},
                     policy=ExecutionPolicy.C1_MANUAL_HYBRID, quality_budget={"max_error": 0.000001, "min_confidence": 0.99, "min_success_probability": 0.999}, shots=64, random_seed=seed),
    ]


def sweep_workloads(size: int = 2000, seed: int = 7) -> list[QueryRequest]:
    rows = dataset(size, seed)
    base = QueryRequest("sweep", "orders", rows, filters=[{"column": "region", "op": "=", "value": "east"}],
                        aggregate={"type": "qexpect", "column": "amount", "observable": "amount_mean"},
                        policy=ExecutionPolicy.C3_ADAPTIVE, shots=1024, random_seed=seed,
                        data_version="sweep-v1", metadata={"workload": "sweep"})
    output: list[QueryRequest] = []
    output.append(replace(base, query_id="sweep-prewarm", policy=ExecutionPolicy.C1_MANUAL_HYBRID,
                          quality_budget={"max_error": 0.2, "min_confidence": 0.95, "min_success_probability": 0.7}))
    for budget in (0.01, 0.03, 0.05, 0.1):
        output.append(replace(base, query_id=f"quality-{budget}", quality_budget={"max_error": budget, "min_confidence": 0.95, "min_success_probability": 0.8}))
    for depth in (8, 16, 32, 128):
        output.append(replace(base, query_id=f"depth-{depth}", resource_budget={"max_depth": depth, "max_qubits": 32, "max_shots": 10000, "max_latency_ms": 5000, "max_two_qubit_gates": 10000}))
    for shots in (64, 256, 1024, 4096):
        output.append(replace(base, query_id=f"shots-{shots}", policy=ExecutionPolicy.C1_MANUAL_HYBRID, shots=shots,
                              quality_budget={"max_error": 0.2, "min_confidence": 0.95, "min_success_probability": 0.7}))
    output.append(replace(base, query_id="ablation-native", force_backend="quantum", encoding_version="native-v1",
                          quality_budget={"max_error": 0.2, "min_confidence": 0.95, "min_success_probability": 0.7}))
    output.append(replace(base, query_id="ablation-tn", force_backend="quantum", encoding_version="tn-digest-v1",
                          quality_budget={"max_error": 0.2, "min_confidence": 0.95, "min_success_probability": 0.7}))
    return output


def all_policies(request: QueryRequest) -> list[QueryRequest]:
    return [replace(request, query_id=f"{request.query_id}-{policy.value}", policy=policy) for policy in ExecutionPolicy]


def strategy_workloads(size: int = 5000, seed: int = 7) -> list[QueryRequest]:
    rows = dataset(size, seed)
    base = QueryRequest("strategy", "strategy_orders", rows, filters=[{"column": "region", "op": "=", "value": "east"}],
                        aggregate={"type": "qexpect", "column": "amount", "observable": "amount_mean"},
                        policy=ExecutionPolicy.C3_ADAPTIVE, shots=4096, random_seed=seed, data_version="strategies-v1",
                        quality_budget={"max_error": 0.1, "min_confidence": 0.95, "min_success_probability": 0.7},
                        metadata={"workload": "strategies"})
    warm = replace(base, query_id="strategy-prewarm", policy=ExecutionPolicy.C1_MANUAL_HYBRID)
    return [warm] + [replace(base, query_id=f"strategy-{strategy.value}", optimization_strategy=strategy)
                     for strategy in OptimizationStrategy]
