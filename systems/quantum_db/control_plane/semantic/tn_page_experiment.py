from __future__ import annotations

import argparse
import csv
import json
import time
from pathlib import Path
from typing import Any

from data_plane.tn.workloads import TNWorkloadService, WorkloadConfig, suggest_workload_config


DEFAULT_DATASET = "cols_8_distinct_10000_corr_8_skew_15"
DEFAULT_FILE = "train-test-data/SyntheticDataset/cols_8_distinct_10000_corr_8_skew_15.csv"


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
                # skip header/non-numeric rows
                continue
            if limit is not None and len(rows) >= limit:
                break
    if not rows:
        raise ValueError(f"no numeric sample rows found in {csv_path}")
    return rows


def estimate_storage_usage(page: Any) -> dict[str, int]:
    tensor_count = 0
    scalar_count = 0
    for tensor in page.tensors:
        tensor_count += 1
        for left in tensor:
            for phys in left:
                scalar_count += len(phys)
    # float64 bytes
    return {
        "tensor_count": tensor_count,
        "scalar_count": scalar_count,
        "estimated_bytes": scalar_count * 8,
    }


def run_experiment(
    *,
    dataset: str,
    csv_path: Path,
    num_sites: int,
    phys_dim: int,
    chi_max: int,
    keep_ratio: float,
    sample_limit: int,
    sample_count: int,
    learning_mode: str,
) -> dict[str, Any]:
    process_log: list[dict[str, Any]] = []

    def log(stage: str, **payload: Any) -> None:
        process_log.append({"timestamp_ms": int(time.time() * 1000), "stage": stage, **payload})

    log("load_samples.start", file=str(csv_path), limit=sample_limit)
    samples = load_samples(csv_path, limit=sample_limit)
    log("load_samples.done", rows=len(samples), cols=len(samples[0]))

    if learning_mode == "auto":
        cfg = suggest_workload_config(samples)
        log(
            "config.auto_suggested",
            config={
                "num_sites": cfg.num_sites,
                "phys_dim": cfg.phys_dim,
                "chi_max": cfg.chi_max,
                "keep_ratio": cfg.keep_ratio,
                "alu_components": list(cfg.alu_components),
            },
        )
    else:
        cfg = WorkloadConfig(num_sites=num_sites, phys_dim=phys_dim, chi_max=chi_max, keep_ratio=keep_ratio)
    service = TNWorkloadService(config=cfg)
    log("tn_page.create.start", dataset=dataset, config={"num_sites": cfg.num_sites, "phys_dim": cfg.phys_dim, "chi_max": cfg.chi_max, "keep_ratio": cfg.keep_ratio, "alu_components": list(cfg.alu_components)})
    page = service.create_page(dataset=dataset, samples=samples)
    log("tn_page.create.done", page_id=page.page_id, summary=page.summary())

    sampled = service.sampling(page, num_samples=sample_count)
    fidelity = service.fidelity(samples, sampled)
    compression_ratio = service.compression_ratio(page, samples)
    storage_usage = estimate_storage_usage(page)
    version_info = service.page_manager.version_of(page.page_id)

    log("metrics.calculated", fidelity=fidelity, compression_ratio=compression_ratio, storage_usage=storage_usage)
    log("tn_page.version", version=version_info.version, updated_at_ms=version_info.updated_at_ms)

    return {
        "dataset": dataset,
        "data_file": str(csv_path),
        "config": {
            "learning_mode": learning_mode,
            "num_sites": cfg.num_sites,
            "phys_dim": cfg.phys_dim,
            "chi_max": cfg.chi_max,
            "keep_ratio": cfg.keep_ratio,
            "alu_components": list(cfg.alu_components),
        },
        "metrics": {
            "fidelity": fidelity,
            "compression_ratio": compression_ratio,
            "storage_usage": storage_usage,
        },
        "page": service.page_manager.describe(page.page_id),
        "process_log": process_log,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="TN-page 实验：构建并评估 fidelity / storage usage / compression ratio")
    parser.add_argument("--dataset", default=DEFAULT_DATASET)
    parser.add_argument("--csv", default=DEFAULT_FILE)
    parser.add_argument("--num-sites", type=int, default=16)
    parser.add_argument("--phys-dim", type=int, default=8)
    parser.add_argument("--chi-max", type=int, default=16)
    parser.add_argument("--keep-ratio", type=float, default=0.25)
    parser.add_argument("--sample-limit", type=int, default=1024)
    parser.add_argument("--sample-count", type=int, default=128)
    parser.add_argument(
        "--learning-mode",
        choices=("manual", "auto"),
        default="manual",
        help="manual: 使用命令行参数; auto: 根据样本自动建议配置",
    )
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
    )

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.log_out:
        Path(args.log_out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
