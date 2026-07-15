from __future__ import annotations

import argparse
import csv
import json
import random
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from data_plane.tn.workloads import TNWorkloadService, WorkloadConfig, suggest_workload_config

DEFAULT_DATASET = "cols_8_distinct_10000_corr_8_skew_15"
DEFAULT_FILE = "train-test-data/SyntheticDataset/cols_8_distinct_10000_corr_8_skew_15.csv"


@dataclass(frozen=True)
class Action:
    num_sites: int
    phys_dim: int
    chi_max: int
    keep_ratio: float


def load_samples(csv_path: Path, *, limit: int | None = None) -> list[list[float]]:
    rows: list[list[float]] = []
    with csv_path.open("r", encoding="utf-8") as f:
        reader = csv.reader(f)
        for row in reader:
            if not row:
                continue
            try:
                rows.append([float(cell) for cell in row])
            except ValueError:
                continue
            if limit is not None and len(rows) >= limit:
                break
    if not rows:
        raise ValueError(f"no numeric sample rows found in {csv_path}")
    return rows


def estimate_storage_usage(page: Any) -> dict[str, int]:
    tensor_count = 0
    dense_scalar_count = 0
    for tensor in page.tensors:
        tensor_count += 1
        for left in tensor:
            for phys in left:
                dense_scalar_count += len(phys)

    physical_dims = tuple(getattr(page.metadata, "physical_dims", ()))
    bond_dims = tuple(getattr(page.metadata, "bond_dims", ()))
    # Dense storage counts the explicit tensor slots. Effective storage counts
    # local marginals plus retained bond spectra, so it must scale with bond rank.
    effective_scalar_count = sum(int(dim) for dim in physical_dims) + sum(int(dim) for dim in bond_dims)
    if effective_scalar_count <= 0:
        effective_scalar_count = dense_scalar_count
    compact_scalar_count = 2 * effective_scalar_count

    return {
        "tensor_count": tensor_count,
        "dense_scalar_count": dense_scalar_count,
        "dense_estimated_bytes": dense_scalar_count * 8,
        "effective_scalar_count": effective_scalar_count,
        "effective_estimated_bytes": effective_scalar_count * 8,
        "compact_scalar_count": compact_scalar_count,
        "compact_estimated_bytes": compact_scalar_count * 8,
        "estimated_bytes": dense_scalar_count * 8,
        "scalar_count": dense_scalar_count,
    }


def calc_metrics(service: TNWorkloadService, page: Any, samples: list[list[float]], sample_count: int) -> dict[str, Any]:
    sampled = service.sampling(page, num_samples=sample_count)
    fidelity = service.fidelity(samples, sampled)
    reconstruction_error = service.reconstruction_error_l1(samples, sampled)
    storage_usage = estimate_storage_usage(page)
    raw_bytes = sum(len(s) for s in samples) * 8
    dense_materialization_ratio = storage_usage["dense_estimated_bytes"] / max(raw_bytes, 1)
    dense_materialization_compression_ratio = raw_bytes / max(storage_usage["dense_estimated_bytes"], 1)
    effective_compression_ratio = raw_bytes / max(storage_usage["compact_estimated_bytes"], 1)
    return {
        "fidelity": fidelity,
        "construction_error": reconstruction_error,
        "reconstruction_error_l1": reconstruction_error,
        "compression_ratio": effective_compression_ratio,
        "dense_compression_ratio": effective_compression_ratio,
        "effective_compression_ratio": effective_compression_ratio,
        "dense_materialization_ratio": dense_materialization_ratio,
        "dense_materialization_compression_ratio": dense_materialization_compression_ratio,
        "storage_usage": storage_usage,
        "raw_input_bytes": raw_bytes,
    }


def run_once(dataset: str, samples: list[list[float]], cfg: WorkloadConfig, sample_count: int) -> dict[str, Any]:
    service = TNWorkloadService(config=cfg)
    t0 = time.perf_counter()
    page = service.create_page(dataset=dataset, samples=samples)
    build_times_ms = (time.perf_counter() - t0) * 1000.0
    metrics = calc_metrics(service, page, samples, sample_count)
    version_info = service.page_manager.version_of(page.page_id)
    return {
        "config": {
            "num_sites": cfg.num_sites,
            "phys_dim": cfg.phys_dim,
            "chi_max": cfg.chi_max,
            "keep_ratio": cfg.keep_ratio,
            "alu_components": list(cfg.alu_components),
        },
        "metrics": {**metrics, "build_times_ms": build_times_ms},
        "page": service.page_manager.describe(page.page_id),
        "page_version": {"version": version_info.version, "updated_at_ms": version_info.updated_at_ms},
    }


def score(metrics: dict[str, Any]) -> float:
    # 越大越好：高 fidelity + 高压缩收益 - 低 L1 reconstruction error
    return float(metrics["fidelity"]) + 0.2 * float(metrics["compression_ratio"]) - 0.5 * float(metrics["construction_error"])


def rl_search(dataset: str, samples: list[list[float]], sample_count: int, episodes: int, seed: int) -> dict[str, Any]:
    rng = random.Random(seed)
    actions = [
        Action(n, p, c, k)
        for n in (4, 8, 12, 16)
        for p in (4, 8, 12)
        for c in (8, 16, 24, 32)
        for k in (0.2, 0.25, 0.33, 0.5)
    ]
    q: dict[Action, float] = {a: 0.0 for a in actions}
    visits: dict[Action, int] = {a: 0 for a in actions}
    epsilon, alpha = 0.2, 0.3
    history: list[dict[str, Any]] = []
    best_run: dict[str, Any] | None = None

    for ep in range(1, episodes + 1):
        if rng.random() < epsilon:
            action = rng.choice(actions)
        else:
            action = max(actions, key=lambda a: q[a])

        run = run_once(
            dataset,
            samples,
            WorkloadConfig(num_sites=action.num_sites, phys_dim=action.phys_dim, chi_max=action.chi_max, keep_ratio=action.keep_ratio),
            sample_count,
        )
        reward = score(run["metrics"])
        visits[action] += 1
        q[action] = q[action] + alpha * (reward - q[action])

        record = {
            "episode": ep,
            "action": action.__dict__,
            "reward": reward,
            "fidelity": run["metrics"]["fidelity"],
            "construction_error": run["metrics"]["construction_error"],
            "compression_ratio": run["metrics"]["compression_ratio"],
            "build_times_ms": run["metrics"]["build_times_ms"],
        }
        history.append(record)
        if best_run is None or reward > score(best_run["metrics"]):
            best_run = run

    assert best_run is not None
    return {"episodes": episodes, "best": best_run, "history": history}


def save_learning_curve_svg(history: list[dict[str, Any]], out_path: Path) -> None:
    w, h, pad = 900, 320, 30
    rewards = [float(x["reward"]) for x in history]
    rmin, rmax = min(rewards), max(rewards)
    span = (rmax - rmin) or 1.0
    points = []
    for i, r in enumerate(rewards):
        x = pad + (w - 2 * pad) * (i / max(1, len(rewards) - 1))
        y = h - pad - (h - 2 * pad) * ((r - rmin) / span)
        points.append(f"{x:.2f},{y:.2f}")
    svg = f"""<svg xmlns='http://www.w3.org/2000/svg' width='{w}' height='{h}'>
<rect width='100%' height='100%' fill='white'/>
<line x1='{pad}' y1='{h-pad}' x2='{w-pad}' y2='{h-pad}' stroke='black'/>
<line x1='{pad}' y1='{pad}' x2='{pad}' y2='{h-pad}' stroke='black'/>
<polyline fill='none' stroke='#2563eb' stroke-width='2' points='{' '.join(points)}'/>
<text x='{pad}' y='18' font-size='13'>RL reward curve</text>
<text x='{w-240}' y='18' font-size='11'>episodes={len(rewards)} rmin={rmin:.4f} rmax={rmax:.4f}</text>
</svg>"""
    out_path.write_text(svg, encoding="utf-8")


def run_experiment(**kwargs: Any) -> dict[str, Any]:
    dataset = str(kwargs["dataset"])
    csv_path = Path(kwargs["csv_path"])
    sample_limit = int(kwargs["sample_limit"])
    sample_count = int(kwargs["sample_count"])
    learning_mode = str(kwargs["learning_mode"])

    process_log: list[dict[str, Any]] = []

    def log(stage: str, **payload: Any) -> None:
        process_log.append({"timestamp_ms": int(time.time() * 1000), "stage": stage, **payload})

    log("load_samples.start", file=str(csv_path), limit=sample_limit)
    samples = load_samples(csv_path, limit=sample_limit)
    log("load_samples.done", rows=len(samples), cols=len(samples[0]))

    if learning_mode == "auto":
        cfg = suggest_workload_config(samples)
        log("config.auto_suggested", config=cfg.__dict__ if hasattr(cfg, "__dict__") else {
            "num_sites": cfg.num_sites, "phys_dim": cfg.phys_dim, "chi_max": cfg.chi_max, "keep_ratio": cfg.keep_ratio
        })
        run = run_once(dataset, samples, cfg, sample_count)
        return {
            "dataset": dataset,
            "data_file": str(csv_path),
            "metrics_definition": {
                "fidelity": "1 - normalized marginal histogram distance proxy",
                "construction_error": "L1 reconstruction error",
                "reconstruction_error_l1": "L1 reconstruction error between source marginal distribution and sampled reconstruction",
                "compression_ratio": "raw_input_bytes / compact TN page bytes; compact bytes = 2 * (sum physical dimensions + sum retained bond ranks) * 8",
                "dense_compression_ratio": "same compression-benefit convention for the compact dense page used in figures",
                "effective_compression_ratio": "raw_input_bytes / compact TN page bytes",
                "dense_materialization_ratio": "explicit dense MPS tensor bytes / raw_input_bytes; diagnostic only",
                "build_times_ms": "TN page construction wall-clock time in milliseconds",
            },
            "result": run,
            "process_log": process_log,
        }

    if learning_mode == "manual":
        cfg = WorkloadConfig(
            num_sites=int(kwargs["num_sites"]),
            phys_dim=int(kwargs["phys_dim"]),
            chi_max=int(kwargs["chi_max"]),
            keep_ratio=float(kwargs["keep_ratio"]),
        )
        run = run_once(dataset, samples, cfg, sample_count)
        return {
            "dataset": dataset,
            "data_file": str(csv_path),
            "metrics_definition": {
                "fidelity": "1 - normalized marginal histogram distance proxy",
                "construction_error": "L1 reconstruction error",
                "reconstruction_error_l1": "L1 reconstruction error between source marginal distribution and sampled reconstruction",
                "compression_ratio": "raw_input_bytes / compact TN page bytes; compact bytes = 2 * (sum physical dimensions + sum retained bond ranks) * 8",
                "dense_compression_ratio": "same compression-benefit convention for the compact dense page used in figures",
                "effective_compression_ratio": "raw_input_bytes / compact TN page bytes",
                "dense_materialization_ratio": "explicit dense MPS tensor bytes / raw_input_bytes; diagnostic only",
                "build_times_ms": "TN page construction wall-clock time in milliseconds",
            },
            "result": run,
            "process_log": process_log,
        }

    # learning_mode == rl
    episodes = int(kwargs["episodes"])
    seed = int(kwargs["seed"])
    rl = rl_search(dataset, samples, sample_count, episodes=episodes, seed=seed)
    log("rl.finished", episodes=episodes, best_config=rl["best"]["config"], best_metrics=rl["best"]["metrics"])

    chart_path = kwargs.get("chart_out")
    if chart_path:
        save_learning_curve_svg(rl["history"], Path(chart_path))
        log("rl.chart_written", path=str(chart_path))

    return {
        "dataset": dataset,
        "data_file": str(csv_path),
        "metrics_definition": {
            "fidelity": "1 - normalized marginal histogram distance proxy",
            "construction_error": "L1 reconstruction error",
            "reconstruction_error_l1": "L1 reconstruction error between source marginal distribution and sampled reconstruction",
            "compression_ratio": "raw_input_bytes / compact TN page bytes; compact bytes = 2 * (sum physical dimensions + sum retained bond ranks) * 8",
            "dense_compression_ratio": "same compression-benefit convention for the compact dense page used in figures",
            "effective_compression_ratio": "raw_input_bytes / compact TN page bytes",
            "dense_materialization_ratio": "explicit dense MPS tensor bytes / raw_input_bytes; diagnostic only",
            "build_times_ms": "TN page construction wall-clock time in milliseconds",
            "reward": "fidelity + 0.2*compression_ratio - 0.5*construction_error",
        },
        "learning": {
            "mode": "rl",
            "episodes": episodes,
            "history": rl["history"],
            "best": rl["best"],
        },
        "process_log": process_log,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="TN-page 实验：构建并评估 fidelity / construction_error / storage usage / compression_ratio")
    parser.add_argument("--dataset", default=DEFAULT_DATASET)
    parser.add_argument("--csv", default=DEFAULT_FILE)
    parser.add_argument("--num-sites", type=int, default=16)
    parser.add_argument("--phys-dim", type=int, default=8)
    parser.add_argument("--chi-max", type=int, default=16)
    parser.add_argument("--keep-ratio", type=float, default=0.25)
    parser.add_argument("--sample-limit", type=int, default=1024)
    parser.add_argument("--sample-count", type=int, default=128)
    parser.add_argument("--learning-mode", choices=("manual", "auto", "rl"), default="manual")
    parser.add_argument("--episodes", type=int, default=100, help="RL 学习轮数，默认100")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--chart-out", default="", help="RL模式可选：学习过程曲线图输出路径（svg）")
    parser.add_argument("--log-out", default="", help="可选：将完整结果JSON写入文件")
    args = parser.parse_args()

    result = run_experiment(
        dataset=args.dataset,
        csv_path=Path(args.csv),
        num_sites=args.num_sites,
        phys_dim=args.phys_dim,
        chi_max=args.chi_max,
        keep_ratio=args.keep_ratio,
        sample_limit=args.sample_limit,
        sample_count=args.sample_count,
        learning_mode=args.learning_mode,
        episodes=args.episodes,
        seed=args.seed,
        chart_out=args.chart_out,
    )

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.log_out:
        Path(args.log_out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
