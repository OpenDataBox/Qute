"""Reproducible streaming benchmarks for Quantum DB data-plane operators.

The source rows are generated deterministically and scanned once.  This makes
million-row traversal practical without pretending that a Python list is a
database, while a bounded reservoir feeds the Qute and TN operators.
"""
from __future__ import annotations

import json
import math
import random
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from data_plane.tn.workloads import TNWorkloadService, WorkloadConfig
from qute.api.query_request import ExecutionPolicy, QueryRequest
from qute.execution.engine import QuteEngine
from qute.quantum.backend.ideal_simulator import IdealSimulatorBackend

_MASK64 = (1 << 64) - 1


def _mix64(value: int) -> int:
    value = (value + 0x9E3779B97F4A7C15) & _MASK64
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & _MASK64
    return value ^ (value >> 31)


@dataclass(frozen=True, slots=True)
class BenchmarkConfig:
    sizes: tuple[int, ...] = (10_000, 100_000, 1_000_000)
    seed: int = 7
    reservoir_size: int = 8_192
    tn_train_samples: int = 2_048
    tn_draws: int = 1_024
    hll_precision: int = 12


class HyperLogLog:
    """Small HLL implementation used only for an explicit distinct-cardinality baseline."""

    def __init__(self, precision: int) -> None:
        if not 4 <= precision <= 18:
            raise ValueError("hll precision must be in [4, 18]")
        self.precision = precision
        self.width = 1 << precision
        self.registers = [0] * self.width

    def add(self, value: int) -> None:
        hashed = _mix64(value)
        index = hashed & (self.width - 1)
        tail = hashed >> self.precision
        rank = (64 - self.precision + 1) if tail == 0 else (64 - self.precision - tail.bit_length() + 1)
        if rank > self.registers[index]:
            self.registers[index] = rank

    def estimate(self) -> float:
        m = self.width
        alpha = 0.673 if m == 16 else 0.697 if m == 32 else 0.709 if m == 64 else 0.7213 / (1.0 + 1.079 / m)
        raw = alpha * m * m / sum(2.0 ** -register for register in self.registers)
        zeroes = self.registers.count(0)
        return m * math.log(m / zeroes) if raw <= 2.5 * m and zeroes else raw


def synthetic_rows(size: int, seed: int) -> Iterable[tuple[int, int, int, int]]:
    """Yield ``(segment, value, region, customer_id)`` without materializing a table."""
    customer_domain = max(1, (size * 3) // 5)
    for row_id in range(size):
        mixed = _mix64(row_id ^ seed)
        segment = mixed & 31
        value = (mixed >> 8) % 10_000
        region = (mixed >> 24) & 7
        customer_id = _mix64(row_id * 3 + seed) % customer_domain
        yield int(segment), int(value), int(region), int(customer_id)


def matches_predicate(row: tuple[int, int, int, int]) -> bool:
    """A selective two-column predicate, roughly 3.125% in expectation."""
    return row[0] < 2 and row[1] < 5_000


def wilson_interval(successes: int, total: int) -> tuple[float, float]:
    if total <= 0:
        return (0.0, 1.0)
    z = 1.959963984540054
    p = successes / total
    denominator = 1.0 + z * z / total
    centre = (p + z * z / (2.0 * total)) / denominator
    margin = z * math.sqrt(p * (1.0 - p) / total + z * z / (4.0 * total * total)) / denominator
    return (max(0.0, centre - margin), min(1.0, centre + margin))


def _sample_to_qute_rows(rows: list[tuple[int, int, int, int]]) -> list[dict[str, int]]:
    return [{"segment": row[0], "value": row[1], "region": row[2], "customer_id": row[3]} for row in rows]


def _run_one(size: int, config: BenchmarkConfig) -> dict[str, Any]:
    if size <= 0:
        raise ValueError("dataset sizes must be positive")
    reservoir_limit = max(config.reservoir_size, config.tn_train_samples)
    rng = random.Random(config.seed + size)
    reservoir: list[tuple[int, int, int, int]] = []
    exact_predicate_count = 0
    exact_distinct: set[int] = set()
    hll = HyperLogLog(config.hll_precision)

    start = time.perf_counter()
    for offset, row in enumerate(synthetic_rows(size, config.seed), start=1):
        if matches_predicate(row):
            exact_predicate_count += 1
        exact_distinct.add(row[3])
        hll.add(row[3])
        if len(reservoir) < reservoir_limit:
            reservoir.append(row)
        else:
            replacement = rng.randrange(offset)
            if replacement < reservoir_limit:
                reservoir[replacement] = row
    traversal_ms = (time.perf_counter() - start) * 1000.0

    sample = reservoir[: min(config.reservoir_size, len(reservoir))]
    sample_hits = sum(matches_predicate(row) for row in sample)
    sample_selectivity = sample_hits / max(1, len(sample))
    predicate_estimate = sample_selectivity * size
    low, high = wilson_interval(sample_hits, len(sample))

    qute = QuteEngine(IdealSimulatorBackend(max_qubits=16))
    qute_result = qute.execute(QueryRequest(
        query_id=f"large-scale-{size}", source="synthetic_stream", rows=_sample_to_qute_rows(sample),
        filters=[{"column": "segment", "op": "<", "value": 2}, {"column": "value", "op": "<", "value": 5_000}],
        aggregate={"type": "count"}, policy=ExecutionPolicy.C0_CLASSICAL,
        data_version=f"synthetic-{size}-{config.seed}", random_seed=config.seed,
    )).to_dict()
    qute_sample_count = int(qute_result["value"])

    tn_rows = [list(map(float, row[:3])) for row in reservoir[: min(config.tn_train_samples, len(reservoir))]]
    tn_service = TNWorkloadService(config=WorkloadConfig(
        num_sites=4, phys_dim=8, chi_max=16, keep_ratio=0.5, alu_components=("wloc",),
    ), seed=config.seed)
    tn_start = time.perf_counter()
    tn_page = tn_service.create_page(dataset=f"large-scale-{size}", samples=tn_rows)
    tn_build_ms = (time.perf_counter() - tn_start) * 1000.0
    tn_draws = tn_service.sampling(tn_page, num_samples=config.tn_draws)
    tn_fidelity = tn_service.fidelity(tn_rows, tn_draws)
    tn_reconstruction_l1 = tn_service.reconstruction_error_l1(tn_rows, tn_draws)

    exact_distinct_count = len(exact_distinct)
    hll_estimate = hll.estimate()
    return {
        "dataset_size": size,
        "traversal": {
            "operator": "streaming_exact_scan", "rows": size, "predicate_matches": exact_predicate_count,
            "elapsed_ms": traversal_ms, "rows_per_second": size / max(traversal_ms / 1000.0, 1e-12),
        },
        "cardinality": {
            "predicate_exact": exact_predicate_count, "predicate_sample_estimate": predicate_estimate,
            "predicate_relative_error": abs(predicate_estimate - exact_predicate_count) / max(1, exact_predicate_count),
            "predicate_wilson_95": [low * size, high * size], "sample_rows": len(sample),
            "qute_c0_sample_count": qute_sample_count,
            "qute_c0_scaled_estimate": qute_sample_count * size / max(1, len(sample)),
            "distinct_exact": exact_distinct_count, "distinct_hll_estimate": hll_estimate,
            "distinct_hll_relative_error": abs(hll_estimate - exact_distinct_count) / max(1, exact_distinct_count),
            "hll_precision": config.hll_precision,
        },
        "sampling": {
            "operator": "uniform_reservoir_then_tn_page_sample", "reservoir_rows": len(reservoir),
            "predicate_sample_hits": sample_hits, "tn_train_rows": len(tn_rows), "tn_draw_requests": config.tn_draws,
            "tn_draw_count": len(tn_draws), "tn_build_ms": tn_build_ms,
            "tn_marginal_fidelity_proxy": tn_fidelity, "tn_reconstruction_error_l1": tn_reconstruction_l1,
            "tn_page": tn_page.summary(),
        },
    }


def run_large_scale_benchmark(config: BenchmarkConfig) -> dict[str, Any]:
    started = time.time()
    results = [_run_one(size, config) for size in config.sizes]
    return {"benchmark": "qdb-large-scale-v1", "started_at_epoch_s": started, "config": asdict(config), "results": results}


def write_report(report: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "large_scale_report.json"
    markdown_path = output_dir / "large_scale_report.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    lines = ["# Quantum DB large-scale operator benchmark", "", "| Rows | Scan rows/s | Exact predicate | Sample estimate | Predicate rel. error | Exact distinct | HLL rel. error | TN fidelity proxy |", "|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for item in report["results"]:
        traversal, cardinality, sampling = item["traversal"], item["cardinality"], item["sampling"]
        lines.append(
            f"| {item['dataset_size']:,} | {traversal['rows_per_second']:.0f} | {cardinality['predicate_exact']} | "
            f"{cardinality['predicate_sample_estimate']:.1f} | {cardinality['predicate_relative_error']:.4f} | "
            f"{cardinality['distinct_exact']} | {cardinality['distinct_hll_relative_error']:.4f} | {sampling['tn_marginal_fidelity_proxy']:.4f} |"
        )
    lines.extend(["", "All predicate estimates are sampling estimates; PostgreSQL-equivalent exact scan counts remain the authority."])
    markdown_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, markdown_path
