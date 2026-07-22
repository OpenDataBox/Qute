from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from control_plane.semantic.workload_semantic import SemanticExperimentConfig, TNSemanticOrchestrator
from data_plane.tn.workloads import TNWorkloadService, WorkloadConfig


@dataclass(slots=True)
class ALUProfile:
    name: str
    num_sites: int
    phys_dim: int
    chi_max: int
    keep_ratio: float


DEFAULT_ALUS = [
    ALUProfile("alu_tiny", 8, 8, 4, 0.2),
    ALUProfile("alu_balanced", 8, 8, 8, 0.25),
    ALUProfile("alu_fidelity", 12, 8, 16, 0.4),
    ALUProfile("alu_storage", 6, 6, 4, 0.15),
]


def load_csv_numeric_rows(path: Path, limit: int, subset_cols: list[int] | None) -> list[list[float]]:
    rows: list[list[float]] = []
    with path.open("r", encoding="utf-8") as f:
        reader = csv.reader(f)
        for raw in reader:
            vals: list[float] = []
            for i, token in enumerate(raw):
                if subset_cols is not None and i not in subset_cols:
                    continue
                try:
                    vals.append(float(token.strip()))
                except ValueError:
                    pass
            if vals:
                rows.append(vals)
            if len(rows) >= limit:
                break
    if not rows:
        raise RuntimeError(f"No numeric rows loaded from {path}")
    min_len = min(len(r) for r in rows)
    return [r[:min_len] for r in rows if len(r) >= min_len]


def estimate_storage_usage(case: dict) -> float:
    tn_page = case.get("tn_page", {})
    phys_dims = tn_page.get("physical_dims", [])
    bond_dims = tn_page.get("bond_dims", [])
    if not phys_dims:
        return 0.0
    # 估算 MPS 参数量：sum(d * Dl * Dr)
    total_params = 0
    n = len(phys_dims)
    for i, d in enumerate(phys_dims):
        dl = 1 if i == 0 else bond_dims[i - 1]
        dr = 1 if i == n - 1 else bond_dims[i]
        total_params += int(d) * int(dl) * int(dr)
    # 假设 float64
    return float(total_params * 8)


def estimate_depth_resource(case: dict) -> dict[str, float]:
    tn_page = case.get("tn_page", {})
    bonds = [int(x) for x in tn_page.get("bond_dims", [])]
    num_tensors = int(tn_page.get("num_tensors", 0))
    depth_est = float(num_tensors + sum(max(1, int(math.log2(max(2, b)))) for b in bonds))
    resource_est = float(sum(bonds) + num_tensors)
    return {"depth_estimate": depth_est, "resource_estimate": resource_est}


def pareto_frontier(rows: list[dict]) -> list[dict]:
    frontier: list[dict] = []
    for r in rows:
        dominated = False
        for other in rows:
            if other is r:
                continue
            better_or_equal = (
                other["fidelity"] >= r["fidelity"]
                and other["storage_usage"] <= r["storage_usage"]
                and other["compression_ratio"] >= r["compression_ratio"]
            )
            strictly_better = (
                other["fidelity"] > r["fidelity"]
                or other["storage_usage"] < r["storage_usage"]
                or other["compression_ratio"] > r["compression_ratio"]
            )
            if better_or_equal and strictly_better:
                dominated = True
                break
        if not dominated:
            frontier.append(r)
    return sorted(frontier, key=lambda x: (-x["fidelity"], x["storage_usage"]))


def theoretical_tn_deepdb_judgement(row: dict) -> str:
    # 仅理论判据：高保真 + 低存储 + 可控复杂度，才“可能”优于经典方法。
    if row["fidelity"] >= 0.9 and row["compression_ratio"] >= 1.2 and row["storage_usage"] <= 64_000 and row["depth_estimate"] <= 80:
        return "可能（理论上）"
    return "不充分（理论上）"


def render_markdown(summary: dict) -> str:
    lines = [
        "# ALU 实验对比报告",
        "",
        f"- dataset: `{summary['dataset']}`",
        f"- samples: {summary['samples']}",
        f"- subset_cols: {summary['subset_cols']}",
        "",
        "## 全量结果",
        "",
        "| ALU | fidelity | compression_ratio | storage_usage(bytes est.) | depth_estimate | resource_estimate | TN/DeepDB理论判据 |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for row in summary["results"]:
        lines.append(
            f"| {row['alu']} | {row['fidelity']:.4f} | {row['compression_ratio']:.4f} | {row['storage_usage']:.0f} | {row['depth_estimate']:.1f} | {row['resource_estimate']:.1f} | {row['theoretical_vs_classic']} |"
        )

    lines.extend(
        [
            "",
            "## Best-by-fidelity",
            f"- {summary['best_by_fidelity']['alu']} ({summary['best_by_fidelity']['fidelity']:.4f})",
            "",
            "## Best-by-storage",
            f"- {summary['best_by_storage']['alu']} ({summary['best_by_storage']['storage_usage']:.0f} bytes est.)",
            "",
            "## Pareto Frontier",
        ]
    )
    for row in summary["pareto_frontier"]:
        lines.append(f"- {row['alu']}: fidelity={row['fidelity']:.4f}, storage={row['storage_usage']:.0f}, compression={row['compression_ratio']:.4f}")

    lines.extend([
        "",
        "## 说明",
        "- 本报告中“是否可能优于经典 TN/DeepDB”仅基于理论阈值判断，不代表实证结论。",
        "- 结论需要在统一硬件、真实工作负载和基线实现上做端到端验证。",
    ])
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="ALU experiment driver for fixed synthetic dataset")
    parser.add_argument("--dataset", default="train-test-data/SyntheticDataset/cols_8_distinct_10000_corr_8_skew_15.csv")
    parser.add_argument("--limit", type=int, default=1024)
    parser.add_argument("--subset-cols", default="", help="comma-separated 0-based column indices")
    parser.add_argument("--out-json", default="artifacts/alu_experiment_summary.json")
    parser.add_argument("--out-md", default="artifacts/alu_experiment_summary.md")
    args = parser.parse_args()

    dataset_path = (ROOT / args.dataset).resolve()
    subset_cols = [int(x) for x in args.subset_cols.split(",") if x.strip()] if args.subset_cols else None
    samples = load_csv_numeric_rows(dataset_path, limit=args.limit, subset_cols=subset_cols)

    results: list[dict] = []
    for profile in DEFAULT_ALUS:
        workload_cfg = WorkloadConfig(
            num_sites=profile.num_sites,
            phys_dim=profile.phys_dim,
            chi_max=profile.chi_max,
            keep_ratio=profile.keep_ratio,
        )
        service = TNWorkloadService(config=workload_cfg, seed=7)
        orchestrator = TNSemanticOrchestrator(service=service, config=SemanticExperimentConfig(data_dir=dataset_path.parent, limit=len(samples)))
        case = orchestrator.run_dataset(profile.name, samples, [str(dataset_path)], "fixed")

        depth_res = estimate_depth_resource(case)
        row = {
            "alu": profile.name,
            "config": asdict(profile),
            "fidelity": float(case["metrics"]["fidelity"]),
            "compression_ratio": float(case["metrics"]["compression_ratio"]),
            "storage_usage": estimate_storage_usage(case),
            **depth_res,
        }
        row["theoretical_vs_classic"] = theoretical_tn_deepdb_judgement(row)
        results.append(row)

    best_by_fidelity = max(results, key=lambda x: x["fidelity"])
    best_by_storage = min(results, key=lambda x: x["storage_usage"])
    frontier = pareto_frontier(results)

    summary = {
        "dataset": str(dataset_path.relative_to(ROOT)),
        "samples": len(samples),
        "subset_cols": subset_cols,
        "results": results,
        "best_by_fidelity": best_by_fidelity,
        "best_by_storage": best_by_storage,
        "pareto_frontier": frontier,
        "notes": {
            "judgement": "理论判据，仅用于提示‘可能性’，非实证优劣结论",
            "classic_baseline": "未直接运行 classic TN/DeepDB 基线，仅做理论阈值映射",
        },
    }

    out_json = ROOT / args.out_json
    out_md = ROOT / args.out_md
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    out_md.write_text(render_markdown(summary), encoding="utf-8")

    print(json.dumps({"out_json": str(out_json), "out_md": str(out_md), "rows": len(results)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
