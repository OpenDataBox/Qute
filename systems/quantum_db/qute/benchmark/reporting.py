from __future__ import annotations

import csv
import json
import math
import statistics
from pathlib import Path
from typing import Any

from .plots import generate_required_plots


TRACE_FIELDS = (
    "query_id", "dataset_size", "policy", "selected_path", "candidate_path_costs", "plan_ms", "prepare_ms",
    "compile_ms", "submit_ms", "queue_ms", "execute_ms", "measure_ms", "postprocess_ms", "validation_ms",
    "fallback_ms", "e2e_ms", "error_or_confidence", "shots", "logical_qubits", "physical_qubits", "depth",
    "two_qubit_gate_count", "cache_hit", "fallback_triggered", "fallback_reason",
    "workload", "max_error", "max_depth", "max_qubits", "encoding_version", "backend_feasible",
    "fallback_rate", "cache_reuse_rate",
    "optimization_strategy",
    "estimated_fidelity", "reconstruction_error", "query_error",
)


def flatten(result: dict[str, Any], dataset_size: int) -> dict[str, Any]:
    trace, timing = result["trace"], result["trace"]["timing_breakdown"]
    quality, resource = trace["quality_contract"], trace["resource_estimate"]
    return {
        "query_id": result["query_id"], "dataset_size": dataset_size, "policy": trace["metadata"]["policy"],
        "selected_path": trace["selected_path"], "candidate_path_costs": json.dumps(trace["candidate_path_costs"], sort_keys=True),
        **{name: timing[name] for name in ("plan_ms", "prepare_ms", "compile_ms", "submit_ms", "queue_ms", "execute_ms", "measure_ms", "postprocess_ms", "validation_ms", "fallback_ms", "e2e_ms")},
        "error_or_confidence": quality.get("estimated_error"), "shots": quality.get("shots", 0),
        "logical_qubits": resource["logical_qubits"], "physical_qubits": resource["physical_qubits"],
        "depth": resource["circuit_depth"], "two_qubit_gate_count": resource["two_qubit_gate_count"],
        "cache_hit": trace["cache_hit"], "fallback_triggered": trace["fallback_triggered"], "fallback_reason": trace["fallback_reason"],
        "workload": trace["metadata"].get("workload", ""), "max_error": trace["metadata"]["quality_budget"].get("max_error"),
        "max_depth": trace["metadata"]["resource_budget"].get("max_depth"), "max_qubits": trace["metadata"]["resource_budget"].get("max_qubits"),
        "encoding_version": trace["metadata"].get("encoding_version"), "backend_feasible": resource["backend_feasible"],
        "fallback_rate": float(bool(trace["fallback_triggered"])), "cache_reuse_rate": float(bool(trace["cache_hit"])),
        "optimization_strategy": trace["metadata"].get("optimization_strategy"),
        "estimated_fidelity": quality.get("estimated_fidelity"),
        "reconstruction_error": trace["metadata"].get("encoding_reconstruction_error", 0.0),
        "query_error": trace.get("result_error_if_known"),
    }


def write_outputs(output_dir: Path, config: dict[str, Any], raw: list[dict[str, Any]], rows: list[dict[str, Any]]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "config.json").write_text(json.dumps(config, indent=2, sort_keys=True), encoding="utf-8")
    with (output_dir / "raw_traces.jsonl").open("w", encoding="utf-8") as handle:
        for item in raw: handle.write(json.dumps(item, sort_keys=True) + "\n")
    with (output_dir / "metrics.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=TRACE_FIELDS); writer.writeheader(); writer.writerows(rows)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(f"{row['workload'] or 'default'}:{row['policy']}", []).append(row)
    summary = {
        key: {
            "runs": len(items),
            "mean_e2e_ms": sum(float(item["e2e_ms"]) for item in items) / len(items),
            "stddev_e2e_ms": statistics.stdev([float(item["e2e_ms"]) for item in items]) if len(items) > 1 else 0.0,
            "ci95_e2e_ms": (1.96 * statistics.stdev([float(item["e2e_ms"]) for item in items]) / math.sqrt(len(items))) if len(items) > 1 else 0.0,
            "fallback_rate": sum(float(item["fallback_rate"]) for item in items) / len(items),
            "cache_reuse_rate": sum(float(item["cache_reuse_rate"]) for item in items) / len(items),
            "mean_error": sum(float(item["error_or_confidence"] or 0.0) for item in items) / len(items),
        }
        for key, items in grouped.items()
    }
    (output_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    dataset_metadata = {"kind": "synthetic_orders", "generator": "qute.benchmark.workloads.dataset",
                        "seed": config.get("seed"), "configured_dataset_size": config.get("dataset_size"),
                        "columns": {"id": "integer", "region": "categorical", "category": "categorical", "amount": "float"}}
    (output_dir / "dataset_metadata.json").write_text(json.dumps(dataset_metadata, indent=2, sort_keys=True), encoding="utf-8")
    calibration_rows = []
    for item in raw:
        trace = item["trace"]
        estimated = sum(float(trace["resource_estimate"].get(name, 0.0)) for name in (
            "estimated_prepare_time_ms", "estimated_compile_time_ms", "estimated_submit_time_ms",
            "estimated_queue_time_ms", "estimated_execution_time_ms", "estimated_measurement_time_ms",
            "estimated_postprocess_time_ms"))
        actual = float(trace["timing_breakdown"]["e2e_ms"])
        calibration_rows.append({"query_id": item["query_id"], "estimated_e2e_ms": estimated,
                                 "observed_e2e_ms": actual, "observed_to_estimated_ratio": actual / estimated if estimated else None})
    (output_dir / "calibration.json").write_text(json.dumps(calibration_rows, indent=2, sort_keys=True), encoding="utf-8")
    ablation = {str(row["encoding_version"]): row for row in rows if str(row["query_id"]).startswith("ablation-")}
    native, tn = ablation.get("native-v1"), ablation.get("tn-digest-v1")
    if native and tn:
        improvements = {
            "prepare_ms": float(tn["prepare_ms"]) < float(native["prepare_ms"]),
            "compile_ms": float(tn["compile_ms"]) < float(native["compile_ms"]),
            "e2e_ms": float(tn["e2e_ms"]) < float(native["e2e_ms"]),
            "physical_qubits": float(tn["physical_qubits"]) < float(native["physical_qubits"]),
            "depth": float(tn["depth"]) < float(native["depth"]),
            "two_qubit_gate_count": float(tn["two_qubit_gate_count"]) < float(native["two_qubit_gate_count"]),
        }
        eligible = any(improvements.values())
        assessment = {"improvements": improvements, "main_experiment_eligible": eligible,
                      "status": "eligible" if eligible else "exploratory"}
        (output_dir / "tn_ablation_assessment.json").write_text(json.dumps(assessment, indent=2, sort_keys=True), encoding="utf-8")
    lines = ["# Qute end-to-end benchmark", "", "| query | policy | path | e2e ms | fallback | cache |", "|---|---:|---|---:|---|---|"]
    for row in rows:
        lines.append(f"| {row['query_id']} | {row['policy']} | {row['selected_path']} | {row['e2e_ms']:.4f} | {row['fallback_triggered']} | {row['cache_hit']} |")
    lines.extend(["", "## Timing breakdown (ms)", "",
                  "| query | plan | prepare | compile | submit | queue | execute | measure | postprocess | validation | fallback |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
    for row in rows:
        lines.append("| {query_id} | {plan_ms:.4f} | {prepare_ms:.4f} | {compile_ms:.4f} | {submit_ms:.4f} | {queue_ms:.4f} | {execute_ms:.4f} | {measure_ms:.4f} | {postprocess_ms:.4f} | {validation_ms:.4f} | {fallback_ms:.4f} |".format(**row))
    lines.extend(["", "Timing uses T_e2e = plan + prepare + compile + submit + queue + execute + measure + postprocess + validation + fallback."])
    (output_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    generate_required_plots(rows, output_dir)
