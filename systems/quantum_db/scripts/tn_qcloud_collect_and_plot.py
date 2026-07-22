from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import sys
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from interface.cdk_service import CdkTNQuantumService
from pyqpanda3.qcloud import DataBase, QCloudJob, QCloudService


FACTOR_LABELS = {
    "distribution_type": "Distribution",
    "distinct": "Distinct",
    "corr": "Correlation",
}


def variant_value(record: dict[str, Any], factor: str) -> Any:
    dataset = record["dataset"]
    return dataset.get(factor, dataset.get("path", ""))


def sort_values(values: set[Any]) -> list[Any]:
    return sorted(values, key=lambda x: (str(type(x)), x))


def mean(values: list[float]) -> float:
    return sum(values) / max(len(values), 1)


def refresh_qcloud_results(data: dict[str, Any], config_path: str) -> None:
    service_cfg = CdkTNQuantumService(config_path=config_path).quantum.adapter.config
    os.environ["QPANDA3_API_KEY"] = service_cfg.api_token
    # Initialize the cloud service once; QCloudJob(job_id) relies on this default context.
    QCloudService(service_cfg.api_token)

    refreshed = 0
    for record in data["records"]:
        quantum = record.setdefault("quantum", {})
        metadata = quantum.setdefault("metadata", {})
        job_id = metadata.get("job_id", "")
        if not job_id:
            continue
        try:
            job = QCloudJob(str(job_id))
            status = str(job.status())
            metadata["status"] = status
            metadata.pop("status_query_error", None)
            pending = "FINISH" not in status.upper()
            metadata["result_pending"] = pending
            if not pending:
                result = job.result()
                try:
                    quantum["counts"] = dict(result.get_counts(base=DataBase.Binary))
                except Exception:
                    quantum["counts"] = dict(result.get_counts())
                try:
                    quantum["probs"] = dict(result.get_probs(base=DataBase.Binary))
                except Exception:
                    quantum["probs"] = {}
            refreshed += 1
        except Exception as exc:
            metadata["status_query_error"] = f"{type(exc).__name__}: {exc}"
    data["status_refresh"] = {"queried_jobs": refreshed}


def aggregate_page_metrics(records: list[dict[str, Any]], factor: str) -> list[dict[str, Any]]:
    grouped: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        if record["factor"] == factor:
            grouped[variant_value(record, factor)].append(record)
    out = []
    for value in sort_values(set(grouped)):
        rows = grouped[value]
        out.append(
            {
                "variant": value,
                "fidelity": mean([float(r["metrics"]["fidelity"]) for r in rows]),
                "compression_ratio": mean([float(r["metrics"]["compression_ratio"]) for r in rows]),
            }
        )
    return out


def aggregate_quantum_metrics(records: list[dict[str, Any]], factor: str) -> list[dict[str, Any]]:
    out = []
    grouped: dict[tuple[Any, str], list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        if record["factor"] == factor:
            grouped[(variant_value(record, factor), record["tn_mode"])].append(record)
    for value in sort_values({key[0] for key in grouped}):
        for mode in ("mps_linear", "tree", "native_mapping"):
            rows = grouped.get((value, mode), [])
            if not rows:
                continue
            out.append(
                {
                    "variant": value,
                    "mode": mode,
                    "qubits": mean([float(r["prepare"]["qubits"]) for r in rows]),
                    "gate_depth": mean([float(r["prepare"]["gate_depth"]) for r in rows]),
                }
            )
    return out


def plot_page_metric(records: list[dict[str, Any]], factor: str, out_dir: Path) -> Path:
    rows = aggregate_page_metrics(records, factor)
    labels = [str(r["variant"]) for r in rows]
    x = list(range(len(rows)))
    width = 0.36

    fig, ax1 = plt.subplots(figsize=(8.5, 5.0), dpi=180)
    ax2 = ax1.twinx()
    ax1.bar([i - width / 2 for i in x], [r["fidelity"] for r in rows], width=width, color="#4C78A8", label="Fidelity")
    ax2.bar([i + width / 2 for i in x], [r["compression_ratio"] for r in rows], width=width, color="#F58518", label="Compression ratio")

    ax1.set_ylabel("Fidelity")
    ax2.set_ylabel("Compression ratio")
    ax1.set_ylim(0, 1.05)
    ax1.set_xticks(x, labels)
    ax1.set_xlabel(FACTOR_LABELS[factor])
    ax1.set_title(f"TN Page Build: {FACTOR_LABELS[factor]}")
    ax1.grid(axis="y", alpha=0.25)
    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc="best")
    fig.tight_layout()
    path = out_dir / f"page_build_{factor}.png"
    fig.savefig(path)
    plt.close(fig)
    return path


def plot_quantum_metric(records: list[dict[str, Any]], factor: str, out_dir: Path) -> Path:
    rows = aggregate_quantum_metrics(records, factor)
    variants = sort_values({r["variant"] for r in rows})
    modes = ["mps_linear", "tree", "native_mapping"]
    colors = {"mps_linear": "#4C78A8", "tree": "#54A24B", "native_mapping": "#E45756"}
    mode_offsets = {"mps_linear": -0.24, "tree": 0.0, "native_mapping": 0.24}
    width = 0.22

    lookup = {(r["variant"], r["mode"]): r for r in rows}
    x = list(range(len(variants)))
    fig, ax1 = plt.subplots(figsize=(9.0, 5.2), dpi=180)
    ax2 = ax1.twinx()
    for mode in modes:
        depth = [lookup[(v, mode)]["gate_depth"] for v in variants]
        qubits = [lookup[(v, mode)]["qubits"] for v in variants]
        xpos = [i + mode_offsets[mode] for i in x]
        ax1.bar(xpos, depth, width=width, color=colors[mode], label=f"{mode} depth")
        ax2.plot(xpos, qubits, color=colors[mode], marker="o", linewidth=1.4, linestyle="--", label=f"{mode} qubits")

    ax1.set_ylabel("Gate depth")
    ax2.set_ylabel("Qubits")
    ax1.set_xticks(x, [str(v) for v in variants])
    ax1.set_xlabel(FACTOR_LABELS[factor])
    ax1.set_title(f"Quantum Load Cost: {FACTOR_LABELS[factor]}")
    ax1.grid(axis="y", alpha=0.25)
    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper center", ncols=2, fontsize=8)
    fig.tight_layout()
    path = out_dir / f"quantum_load_{factor}.png"
    fig.savefig(path)
    plt.close(fig)
    return path


def write_report(data: dict[str, Any], paths: list[Path], out_path: Path) -> None:
    records = data["records"]
    statuses = Counter(r.get("quantum", {}).get("metadata", {}).get("status", "<missing>") for r in records)
    modes = Counter(r.get("quantum", {}).get("execution_mode", "") for r in records)
    finished = sum(1 for r in records if r.get("quantum", {}).get("counts"))

    lines = [
        "# TN QCloud Complete Run Results",
        "",
        f"- Jobs: {len(records)}",
        f"- Backend: {records[0]['quantum']['backend'] if records else ''}",
        f"- Rows fixed: {data['rows_fixed']}",
        f"- Shots per job: {data['shots']}",
        f"- Execution modes: {dict(modes)}",
        f"- Finished jobs with counts: {finished}",
        f"- Status distribution: {dict(statuses)}",
        "",
        "## Generated Figures",
    ]
    for path in paths:
        lines.append(f"- `{path}`")
    lines += [
        "",
        "## Mode Cost Summary",
        "| mode | prepare qubits | prepare depth | gate counts | routed depth | CZ-eq ops | swaps |",
        "|---|---:|---:|---|---:|---:|---:|",
    ]
    for mode in ("mps_linear", "tree", "native_mapping"):
        row = next(r for r in records if r["tn_mode"] == mode)
        h = row["hardware_cost"]
        p = row["prepare"]
        lines.append(
            f"| {mode} | {p['qubits']} | {p['gate_depth']} | `{json.dumps(p['gate_counts'], sort_keys=True)}` | "
            f"{h['routed_depth']} | {h['routed_cz_equivalent_ops']} | {h['routing_swap_count']} |"
        )
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="artifacts/tn_single_factor_qcloud_48jobs_status.json")
    parser.add_argument("--config", default="config/tn_quantum_experiment.json")
    parser.add_argument("--out-json", default="artifacts/tn_single_factor_qcloud_48jobs_complete.json")
    parser.add_argument("--out-report", default="artifacts/tn_single_factor_qcloud_48jobs_complete_report.md")
    parser.add_argument("--fig-dir", default="artifacts/figures")
    args = parser.parse_args()

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    refresh_qcloud_results(data, args.config)
    out_json = Path(args.out_json)
    out_json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    fig_dir = Path(args.fig_dir)
    fig_dir.mkdir(parents=True, exist_ok=True)
    figures: list[Path] = []
    for factor in ("distribution_type", "distinct", "corr"):
        figures.append(plot_page_metric(data["records"], factor, fig_dir))
    for factor in ("distribution_type", "distinct", "corr"):
        figures.append(plot_quantum_metric(data["records"], factor, fig_dir))
    write_report(data, figures, Path(args.out_report))

    statuses = Counter(r.get("quantum", {}).get("metadata", {}).get("status", "<missing>") for r in data["records"])
    print(json.dumps({"records": len(data["records"]), "statuses": dict(statuses), "figures": [str(p) for p in figures]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
