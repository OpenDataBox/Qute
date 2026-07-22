from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data_plane.config_loader import load_runtime_config
from interface.cdk_service import CdkTNQuantumService, TNBuildRequest
from scripts.tn_page_experiment import calc_metrics
from data_plane.tn.workloads import TNWorkloadService, WorkloadConfig


DATASET_RE = re.compile(
    r"cols_(?P<cols>\d+)_distinct_(?P<distinct>\d+)_corr_(?P<corr>\d+)_skew_(?P<skew>\d+)(?P<nohead>_nohead)?\.csv$"
)


def parse_dataset(path: Path) -> dict[str, Any] | None:
    match = DATASET_RE.match(path.name)
    if not match:
        return None
    out: dict[str, Any] = {k: int(v) for k, v in match.groupdict().items() if k != "nohead" and v is not None}
    out["header_mode"] = "nohead" if match.group("nohead") else "header"
    out["distribution_type"] = "skewed" if out["skew"] else "uniform"
    out["path"] = str(path)
    return out


def load_rows(path: Path, limit: int) -> list[list[float]]:
    rows: list[list[float]] = []
    with path.open("r", encoding="utf-8") as f:
        for row in csv.reader(f):
            try:
                rows.append([float(v) for v in row])
            except ValueError:
                continue
            if len(rows) >= limit:
                break
    return rows


def check_environment(config_path: Path) -> dict[str, Any]:
    runtime = load_runtime_config(config_path)
    quantum = dict(runtime.get("quantum", {}))
    raw_api_base = str(quantum.get("api_base", "")).strip()
    parsed_api_base = urlparse(raw_api_base)
    api_base_is_url = bool(parsed_api_base.scheme and parsed_api_base.hostname)
    api_token = str(quantum.get("api_token", "")).strip()
    qcloud_token_from_api_base = bool(raw_api_base and not api_base_is_url and not api_token)
    hardware_profile_path = Path(str(quantum.get("hardware_profile", "")))
    hardware_api_key_configured = False
    if hardware_profile_path.exists():
        try:
            hardware_profile = json.loads(hardware_profile_path.read_text(encoding="utf-8"))
            hardware_api_key_configured = bool(str(hardware_profile.get("API_KEY", "")).strip())
        except (OSError, json.JSONDecodeError):
            hardware_api_key_configured = False
    bundled_spec = importlib.util.find_spec("pyqpanda3")
    system_probe = subprocess.run(
        [
            "python3",
            "-c",
            (
                "import importlib.util, json; "
                "spec=importlib.util.find_spec('pyqpanda3'); "
                "status={'spec': bool(spec), 'origin': getattr(spec, 'origin', '') if spec else ''}; "
                "\ntry:\n import pyqpanda3\n status['import_ok']=True\n status['version']=getattr(pyqpanda3,'__version__','unknown')\n"
                "except Exception as e:\n status['import_ok']=False\n status['error']=type(e).__name__ + ': ' + str(e)\n"
                "print(json.dumps(status, ensure_ascii=False))"
            ),
        ],
        capture_output=True,
        text=True,
    )
    try:
        system_status = json.loads(system_probe.stdout.strip() or "{}")
    except json.JSONDecodeError:
        system_status = {"import_ok": False, "error": system_probe.stderr.strip()}
    return {
        "config_path": str(config_path),
        "api_base_configured": api_base_is_url,
        "api_base_value_looks_like_token": qcloud_token_from_api_base,
        "api_token_configured": bool(api_token or qcloud_token_from_api_base),
        "hardware_profile_api_key_configured": hardware_api_key_configured,
        "hardware_profile": quantum.get("hardware_profile", ""),
        "bundled_python_pyqpanda3_installed": bundled_spec is not None,
        "system_python_pyqpanda3": system_status,
        "api_note": "REST uses quantum.api_base when it is an https URL. QPanda3 qcloud SDK uses the API key with its default cloud URL when api_base is empty or looks like a token.",
    }


def select_cases(dataset_dir: Path) -> list[dict[str, Any]]:
    all_cases = [case for p in dataset_dir.glob("*.csv") if (case := parse_dataset(p)) is not None]
    existing = {(c["cols"], c["distinct"], c["corr"], c["skew"], c["header_mode"]): c for c in all_cases}
    baseline = {"cols": 8, "distinct": 10000, "corr": 8, "skew": 15, "header_mode": "header"}

    specs = [
        ("distribution_type", [{**baseline, "skew": 0}, baseline]),
        ("cols", [{**baseline, "cols": 4}, baseline]),
        ("distinct", [{**baseline, "distinct": 100}, {**baseline, "distinct": 1000}, baseline]),
        ("corr", [{**baseline, "corr": 0}, {**baseline, "corr": 4}, baseline]),
        ("skew", [{**baseline, "skew": 0}, {**baseline, "skew": 5}, {**baseline, "skew": 10}, baseline]),
        ("header_mode", [baseline, {**baseline, "header_mode": "nohead"}]),
    ]

    selected: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for factor, variants in specs:
        for spec in variants:
            key = (spec["cols"], spec["distinct"], spec["corr"], spec["skew"], spec["header_mode"])
            case = existing.get(key)
            if case is None:
                continue
            row = dict(case)
            row["factor"] = factor
            row["baseline"] = spec == baseline
            unique = (factor, row["path"])
            if unique not in seen:
                selected.append(row)
                seen.add(unique)
    return selected


def run_tn_metrics(samples: list[list[float]], dataset_id: str, mode: str, runtime: dict[str, Any], sample_count: int) -> dict[str, Any]:
    cfg = WorkloadConfig(
        num_sites=int(runtime["num_sites"]),
        phys_dim=int(runtime["phys_dim"]),
        chi_max=int(runtime["chi_max"]),
        keep_ratio=float(runtime["keep_ratio"]),
        tn_mode=mode,
    )
    service = TNWorkloadService(config=cfg)
    page = service.create_page(dataset=dataset_id, samples=samples)
    return calc_metrics(service, page, samples, sample_count)


def main() -> None:
    parser = argparse.ArgumentParser(description="Fixed-row single-factor TN hardware-cost experiment")
    parser.add_argument("--dataset-dir", default="train-test-data/SyntheticDataset")
    parser.add_argument("--config", default="config/tn_quantum_experiment.json")
    parser.add_argument("--rows", type=int, default=256)
    parser.add_argument("--shots", type=int, default=128)
    parser.add_argument("--out", default="artifacts/tn_single_factor_hardware_experiment.json")
    args = parser.parse_args()

    runtime = load_runtime_config(args.config)
    service = CdkTNQuantumService(config_path=args.config)
    cases = select_cases(Path(args.dataset_dir))
    sample_count = int(runtime.get("sample_num_for_fidelity", 64))

    records: list[dict[str, Any]] = []
    for case in cases:
        samples = load_rows(Path(case["path"]), args.rows)
        if len(samples) != args.rows:
            continue
        for mode in ("mps_linear", "tree", "native_mapping"):
            dataset_id = f"{Path(case['path']).stem}:{mode}"
            hardware = service.invoke(TNBuildRequest(dataset=dataset_id, samples=samples, tn_mode=mode, shots=args.shots))
            metrics = run_tn_metrics(samples, dataset_id, mode, runtime, sample_count)
            records.append(
                {
                    "factor": case["factor"],
                    "dataset": case,
                    "rows": len(samples),
                    "tn_mode": mode,
                    "metrics": {
                        "fidelity": metrics["fidelity"],
                        "reconstruction_error_l1": metrics["reconstruction_error_l1"],
                        "compression_ratio": metrics["compression_ratio"],
                        "dense_compression_ratio": metrics["dense_compression_ratio"],
                        "effective_compression_ratio": metrics["effective_compression_ratio"],
                        "dense_materialization_ratio": metrics["dense_materialization_ratio"],
                        "dense_materialization_compression_ratio": metrics["dense_materialization_compression_ratio"],
                        "storage_usage": metrics["storage_usage"],
                        "raw_input_bytes": metrics["raw_input_bytes"],
                    },
                    "hardware_cost": hardware["hardware_cost"],
                    "qubit_load_info": hardware.get("qubit_load_info", {}),
                    "prepare": {
                        "qubits": hardware["prepare_qubits"],
                        "gate_depth": hardware["prepare_gate_depth"],
                        "gate_counts": hardware["prepare_gate_counts"],
                    },
                    "quantum": {
                        "backend": hardware["quantum_backend"],
                        "shots": hardware["quantum_shots"],
                        "counts": hardware["quantum_counts"],
                        "metadata": hardware.get("quantum_metadata", {}),
                        "execution_mode": hardware.get("cloud_execution_mode", ""),
                    },
                    "cloud_api_enabled": hardware["cloud_api_enabled"],
                }
            )

    result = {
        "experiment": "single_factor_fixed_rows_hardware_cost",
        "rows_fixed": args.rows,
        "shots": args.shots,
        "factors": sorted({r["factor"] for r in records}),
        "environment": check_environment(Path(args.config)),
        "records": records,
    }
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
