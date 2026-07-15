from __future__ import annotations

import argparse
import json
import random
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data_plane.tn.compute import TNCompute
from data_plane.tn.exproter import TNExporter
from data_plane.tn.cache import TNMultiLayerCache
from data_plane.tn.page_manager import TNPageManager


@dataclass
class CaseResult:
    dataset: str
    keep_ratio: float
    chi_max: int
    trunc_eps: float
    status: str
    num_tensors: int = 0
    bond_dims: list[int] | None = None
    locality: float | None = None
    cache_hit_rate: float | None = None
    unified_score: float | None = None
    plan_cache_hit: bool = False
    artifact_cache_hit: bool = False
    export_ok: bool = False
    detail: str = ""


def generate_samples(kind: str, n: int, rows: int, cols: int, seed: int) -> list[list[list[float]]]:
    rng = random.Random(seed)
    samples: list[list[list[float]]] = []
    for _ in range(n):
        grid: list[list[float]] = [[0.0 for _ in range(cols)] for _ in range(rows)]
        if kind == "gaussian_weak":
            for r in range(rows):
                for c in range(cols):
                    grid[r][c] = rng.gauss(0.0, 1.0)
        elif kind == "local_strong":
            for r in range(rows):
                prev = rng.gauss(0.0, 1.0)
                for c in range(cols):
                    cur = 0.85 * prev + 0.15 * rng.gauss(0.0, 1.0)
                    grid[r][c] = cur
                    prev = cur
        else:
            raise ValueError(f"unknown dataset kind: {kind}")
        samples.append(grid)
    return samples


def _quality_annotation(page_locality: float, keep_ratio: float, chi_max: int) -> dict[str, float]:
    # 统一打分输入：utility越大越好，其余成本越小越好。
    return {
        "query_utility": max(0.0, min(1.0, 0.4 + 0.6 * page_locality)),
        "approximation_error": max(0.0, min(1.0, 1.0 - keep_ratio)),
        "reconstruction_cost": max(0.0, min(1.0, chi_max / 16.0)),
        "fidelity_loss": max(0.0, min(1.0, 0.6 - 0.4 * keep_ratio)),
        "materialization_latency": max(0.0, min(1.0, 0.1 + chi_max / 20.0)),
    }


def run_case(
    dataset: str,
    samples: list[Any],
    *,
    keep_ratio: float,
    chi_max: int,
    trunc_eps: float,
    num_sites: int,
    phys_dim: int,
    seed: int,
) -> CaseResult:
    compute = TNCompute(seed=seed)
    manager = TNPageManager(cache=TNMultiLayerCache())
    exporter = TNExporter()
    layered_cache = TNMultiLayerCache()

    try:
        query_text = f"SELECT tn_plan FROM {dataset} WHERE keep={keep_ratio}"
        q_entry = layered_cache.query.put(query_text, parser_version="v1")

        page_id = f"{dataset}-k{keep_ratio}-chi{chi_max}-eps{trunc_eps}"
        page = compute.fit_mps_from_samples(
            samples,
            page_id=page_id,
            num_sites=num_sites,
            phys_dim=phys_dim,
            chi_max=chi_max,
            trunc_eps=trunc_eps,
            keep_ratio=keep_ratio,
        )
        manager.create(page)
        _ = manager.load(page.page_id)
        _ = manager.load(page.page_id)  # 增加 cache hit

        quality = _quality_annotation(float(page.stats.get("locality", 0.0)), keep_ratio, chi_max)
        plan_entry = layered_cache.plan.put(
            query_fingerprint=q_entry.fingerprint,
            tn_graph={"nodes": num_sites, "edges": max(num_sites - 1, 0)},
            rewrite_result={"rule_set": "storel-lite", "rewrite_steps": 2},
            contraction_order=list(range(num_sites)),
            slicing_strategy={"slice_dim": 1, "slice_size": 4},
            physical_layout_choice={"backend": "simulator", "layout": "line"},
            execution_path=["query-cache", "plan-cache", "artifact-cache", "execute"],
            quality_annotation=quality,
        )

        artifact_entry = layered_cache.artifact.put(
            artifact_type="tn_page",
            artifact_id=page.page_id,
            plan_id=plan_entry.plan_id,
            payload=page.summary(),
        )

        plan_hit = layered_cache.plan.get(plan_entry.plan_id) is not None
        artifact_hit = layered_cache.artifact.get(artifact_type="tn_page", artifact_id=artifact_entry.artifact_id) is not None

        page.update_stats(unified_score=plan_entry.score)

        packet = exporter.export(
            page,
            target_backend="simulator",
            allowed_encodings=["fft_topk"],
            max_two_qubit_depth=128,
        )
        exporter.validate(packet)

        cache_stats = manager.cache.snapshot()
        return CaseResult(
            dataset=dataset,
            keep_ratio=keep_ratio,
            chi_max=chi_max,
            trunc_eps=trunc_eps,
            status="ok",
            num_tensors=len(page.tensors),
            bond_dims=list(page.metadata.bond_dims),
            locality=page.stats.get("locality"),
            cache_hit_rate=cache_stats.get("hit_rate"),
            unified_score=plan_entry.score,
            plan_cache_hit=plan_hit,
            artifact_cache_hit=artifact_hit,
            export_ok=True,
        )
    except Exception as exc:  # 测试脚本层保留异常信息
        return CaseResult(
            dataset=dataset,
            keep_ratio=keep_ratio,
            chi_max=chi_max,
            trunc_eps=trunc_eps,
            status="error",
            detail=f"{type(exc).__name__}: {exc}",
        )


def run_negative_cases(seed: int) -> list[CaseResult]:
    compute = TNCompute(seed=seed)
    out: list[CaseResult] = []

    negatives = [
        ("invalid_empty", [], "empty samples"),
        ("invalid_shape", [[[1.0]], [[1.0, 2.0]]], "inconsistent flattened size"),
    ]
    for name, samples, note in negatives:
        try:
            compute.fit_mps_from_samples(samples, page_id=name, num_sites=4)
            out.append(CaseResult(dataset=name, keep_ratio=0.25, chi_max=16, trunc_eps=1e-4, status="unexpected_pass", detail=note))
        except Exception as exc:
            out.append(
                CaseResult(
                    dataset=name,
                    keep_ratio=0.25,
                    chi_max=16,
                    trunc_eps=1e-4,
                    status="expected_error",
                    detail=f"{type(exc).__name__}: {exc}",
                )
            )
    return out


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Closed test harness for TN page modules")
    parser.add_argument("--num-samples", type=int, default=64)
    parser.add_argument("--rows", type=int, default=4)
    parser.add_argument("--cols", type=int, default=4)
    parser.add_argument("--num-sites", type=int, default=8)
    parser.add_argument("--phys-dim", type=int, default=8)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--output", type=Path, default=None, help="Optional JSONL output path")
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    datasets = {
        "gaussian_weak": generate_samples("gaussian_weak", args.num_samples, args.rows, args.cols, args.seed),
        "local_strong": generate_samples("local_strong", args.num_samples, args.rows, args.cols, args.seed + 1),
    }

    keep_ratios = [0.1, 0.25, 0.5]
    chi_values = [4, 8, 16]
    trunc_values = [1e-2, 1e-4]

    results: list[CaseResult] = []
    for dataset_name, samples in datasets.items():
        for keep_ratio in keep_ratios:
            for chi_max in chi_values:
                for trunc_eps in trunc_values:
                    results.append(
                        run_case(
                            dataset_name,
                            samples,
                            keep_ratio=keep_ratio,
                            chi_max=chi_max,
                            trunc_eps=trunc_eps,
                            num_sites=args.num_sites,
                            phys_dim=args.phys_dim,
                            seed=args.seed,
                        )
                    )

    results.extend(run_negative_cases(args.seed))

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8") as fp:
            for row in results:
                fp.write(json.dumps(asdict(row), ensure_ascii=False) + "\n")

    print(
        "dataset\tstatus\tkeep_ratio\tchi_max\ttrunc_eps\tnum_tensors\tlocality"
        "\tcache_hit_rate\tunified_score\tplan_cache_hit\tartifact_cache_hit\tdetail"
    )
    for row in results:
        print(
            f"{row.dataset}\t{row.status}\t{row.keep_ratio}\t{row.chi_max}\t{row.trunc_eps}"
            f"\t{row.num_tensors}\t{row.locality}\t{row.cache_hit_rate}\t{row.unified_score}"
            f"\t{row.plan_cache_hit}\t{row.artifact_cache_hit}\t{row.detail}"
        )


if __name__ == "__main__":
    main()
