from __future__ import annotations

import csv
import json
import os
import random
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from control_plane.semantic.workload_semantic import SemanticExperimentConfig, TNSemanticOrchestrator
from data_plane.tn.workloads import TNWorkloadService, WorkloadConfig, suggest_workload_config

DATASET_NAMES = ("Forest", "IMDB", "XueTang", "Synthetic Dataset")
SUPPORTED_SUFFIX = {".csv", ".tsv", ".json", ".jsonl", ".txt"}


def _flatten_numeric(value: Any) -> list[float]:
    if isinstance(value, bool):
        return [1.0 if value else 0.0]
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            return [float(text)]
        except ValueError:
            return []
    if isinstance(value, dict):
        out: list[float] = []
        for v in value.values():
            out.extend(_flatten_numeric(v))
        return out
    if isinstance(value, (list, tuple)):
        out: list[float] = []
        for v in value:
            out.extend(_flatten_numeric(v))
        return out
    return []


def _read_csv(path: Path, delim: str = ",", limit: int = 4096) -> list[list[float]]:
    rows: list[list[float]] = []
    with path.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter=delim)
        for rec in reader:
            vals: list[float] = []
            for v in rec.values():
                vals.extend(_flatten_numeric(v))
            if vals:
                rows.append(vals)
            if len(rows) >= limit:
                break
    return rows


def _read_json(path: Path, limit: int = 4096) -> list[list[float]]:
    rows: list[list[float]] = []
    if path.suffix == ".jsonl":
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                vals = _flatten_numeric(json.loads(line))
                if vals:
                    rows.append(vals)
                if len(rows) >= limit:
                    break
        return rows

    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        for obj in payload:
            vals = _flatten_numeric(obj)
            if vals:
                rows.append(vals)
            if len(rows) >= limit:
                break
    elif isinstance(payload, dict):
        vals = _flatten_numeric(payload)
        if vals:
            rows.append(vals)
    return rows


def _read_txt(path: Path, limit: int = 4096) -> list[list[float]]:
    rows: list[list[float]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            nums: list[float] = []
            for token in line.strip().replace(",", " ").split():
                try:
                    nums.append(float(token))
                except ValueError:
                    pass
            if nums:
                rows.append(nums)
            if len(rows) >= limit:
                break
    return rows


def _load_dataset_file(path: Path, limit: int) -> list[list[float]]:
    if path.suffix == ".csv":
        return _read_csv(path, ",", limit)
    if path.suffix == ".tsv":
        return _read_csv(path, "\t", limit)
    if path.suffix in {".json", ".jsonl"}:
        return _read_json(path, limit)
    if path.suffix == ".txt":
        return _read_txt(path, limit)
    return []


def _find_dataset_files(base_dir: Path, dataset_name: str) -> list[Path]:
    key = dataset_name.lower().replace(" ", "")
    files: list[Path] = []
    for p in base_dir.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_SUFFIX:
            continue
        stem = p.stem.lower().replace(" ", "")
        full = str(p).lower().replace(" ", "")
        if key in stem or key in full:
            files.append(p)
    files.sort()
    return files


def _synthetic_samples(limit: int, width: int = 8) -> list[list[float]]:
    rng = random.Random(7)
    out: list[list[float]] = []
    for _ in range(limit):
        base = [rng.gauss(0.0, 1.0) for _ in range(width)]
        out.append(base)
    return out


def run_experiments(base_dir: Path, limit: int, base_workload: WorkloadConfig, semantic_config: SemanticExperimentConfig, *, allow_synthetic_fallback: bool) -> dict[str, Any]:
    if not base_dir.exists():
        raise FileNotFoundError(f"TN_DATA_DIR does not exist: {base_dir}")

    results: list[dict[str, Any]] = []
    discovered: dict[str, list[str]] = {}
    failures: list[dict[str, str]] = []

    for dataset in DATASET_NAMES:
        files = _find_dataset_files(base_dir, dataset)
        discovered[dataset] = [str(f.relative_to(base_dir)) for f in files]
        samples: list[list[float]] = []

        for f in files:
            rows = _load_dataset_file(f, limit=limit)
            if rows:
                samples.extend(rows)
            if len(samples) >= limit:
                break

        source = "file"
        if not samples:
            if allow_synthetic_fallback:
                samples = _synthetic_samples(limit)
                source = "synthetic"
            else:
                failures.append({"dataset": dataset, "reason": "匹配的文件中没有可解析的数值行"})
                continue

        min_len = min(len(row) for row in samples)
        samples = [row[:min_len] for row in samples if len(row) >= min_len][:limit]
        dynamic_cfg = suggest_workload_config(
            samples,
            max_num_sites=base_workload.num_sites,
            max_phys_dim=base_workload.phys_dim,
            max_chi=base_workload.chi_max,
        )
        service = TNWorkloadService(config=dynamic_cfg, seed=None)
        orchestrator = TNSemanticOrchestrator(service=service, config=semantic_config)
        case = orchestrator.run_dataset(dataset, samples, discovered[dataset], source)
        case["dynamic_config"] = {
            "num_sites": dynamic_cfg.num_sites,
            "phys_dim": dynamic_cfg.phys_dim,
            "chi_max": dynamic_cfg.chi_max,
            "keep_ratio": dynamic_cfg.keep_ratio,
        }
        results.append(case)

    if failures and not allow_synthetic_fallback:
        raise RuntimeError(f"dataset loading failures: {failures}")

    return {"base_dir": str(base_dir), "datasets": results, "discovered_files": discovered}


def main() -> None:
    base_dir = Path(os.getenv("TN_DATA_DIR", "/storage/train-test-data"))
    limit = int(os.getenv("TN_LIMIT", "512"))
    allow_fallback = os.getenv("TN_ALLOW_SYNTHETIC_FALLBACK", "0") in {"1", "true", "TRUE"}

    workload_config = WorkloadConfig(
        num_sites=int(os.getenv("TN_NUM_SITES", "16")),
        phys_dim=int(os.getenv("TN_PHYS_DIM", "8")),
        chi_max=int(os.getenv("TN_CHI_MAX", "16")),
        keep_ratio=float(os.getenv("TN_KEEP_RATIO", "0.25")),
    )
    semantic_config = SemanticExperimentConfig(data_dir=base_dir, limit=limit, allow_synthetic_fallback=allow_fallback)

    out = run_experiments(base_dir, limit, workload_config, semantic_config, allow_synthetic_fallback=allow_fallback)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
