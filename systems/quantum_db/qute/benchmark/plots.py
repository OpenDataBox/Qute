from __future__ import annotations

import html
from pathlib import Path
from typing import Any, Callable


COLORS = ("#2563eb", "#0f766e", "#d97706", "#dc2626", "#7c3aed", "#0891b2", "#65a30d", "#be123c", "#475569", "#9333ea")


def _svg_bars(title: str, labels: list[str], series: list[tuple[str, list[float]]], path: Path) -> None:
    width, height, margin = 1000, 480, 70
    max_value = max((value for _, values in series for value in values), default=1.0) or 1.0
    group_width = (width - 2 * margin) / max(1, len(labels))
    bar_width = group_width / max(1, len(series) + 1)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">',
             '<rect width="100%" height="100%" fill="white"/>', f'<text x="{margin}" y="30" font-size="20">{html.escape(title)}</text>']
    for index, label in enumerate(labels):
        x0 = margin + index * group_width
        for sidx, (name, values) in enumerate(series):
            value = values[index] if index < len(values) else 0.0
            bar_height = (height - 2 * margin) * value / max_value
            x, y = x0 + sidx * bar_width, height - margin - bar_height
            parts.append(f'<rect x="{x:.2f}" y="{y:.2f}" width="{bar_width * .85:.2f}" height="{bar_height:.2f}" fill="{COLORS[sidx % len(COLORS)]}"/>')
        parts.append(f'<text x="{x0:.2f}" y="{height-margin+18}" font-size="10" transform="rotate(25 {x0:.2f},{height-margin+18})">{html.escape(label[:24])}</text>')
    for sidx, (name, _) in enumerate(series):
        parts.append(f'<rect x="{margin+sidx*150}" y="45" width="12" height="12" fill="{COLORS[sidx % len(COLORS)]}"/><text x="{margin+16+sidx*150}" y="56" font-size="11">{html.escape(name)}</text>')
    parts.append(f'<text x="10" y="{height/2}" font-size="11" transform="rotate(-90 10,{height/2})">value</text></svg>')
    path.write_text("".join(parts), encoding="utf-8")


def generate_required_plots(rows: list[dict[str, Any]], output_dir: Path) -> list[Path]:
    plot_dir = output_dir / "plots"; plot_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[Path] = []
    timing_names = ("plan_ms", "prepare_ms", "compile_ms", "execute_ms", "postprocess_ms", "validation_ms", "fallback_ms")
    specs: list[tuple[str, str, list[dict[str, Any]], list[tuple[str, Callable[[dict[str, Any]], float]]]]] = [
        ("e2e_breakdown.svg", "End-to-end timing breakdown", rows[:12], [(name, lambda row, n=name: float(row[n])) for name in timing_names]),
        ("policy_latency.svg", "C0/C1/C2/C3 latency", [r for r in rows if r["query_id"].startswith("cold-")], [("e2e_ms", lambda r: float(r["e2e_ms"]))]),
        ("quality_path_selection.svg", "Quality budget and selected-path latency", [r for r in rows if r["query_id"].startswith("quality-")], [("e2e_ms", lambda r: float(r["e2e_ms"])), ("fallback", lambda r: float(bool(r["fallback_triggered"]))) ]),
        ("budget_fallback_rate.svg", "Depth budget and fallback", [r for r in rows if r["query_id"].startswith("depth-")], [("fallback", lambda r: float(bool(r["fallback_triggered"]))), ("depth", lambda r: float(r["depth"]))]),
        ("cold_warm_cache.svg", "Cold versus warm reusable artifacts", [r for r in rows if r["query_id"].startswith(("cold-q1-C3", "warm-"))], [("e2e_ms", lambda r: float(r["e2e_ms"])), ("cache_hit", lambda r: float(bool(r["cache_hit"]))) ]),
        ("shots_error.svg", "Shots versus observed error", [r for r in rows if r["query_id"].startswith("shots-")], [("error", lambda r: float(r["error_or_confidence"] or 0.0))]),
        ("backend_feasibility.svg", "Backend feasibility matrix", rows, [("feasible", lambda r: float(bool(r["backend_feasible"]))), ("fallback", lambda r: float(bool(r["fallback_triggered"]))) ]),
        ("tn_native_ablation.svg", "TN digest versus native encoding", [r for r in rows if r["query_id"].startswith("ablation-")], [("e2e_ms", lambda r: float(r["e2e_ms"])), ("qubits", lambda r: float(r["physical_qubits"]))]),
    ]
    for filename, title, selected, series_spec in specs:
        path = plot_dir / filename
        _svg_bars(title, [str(row["query_id"]) for row in selected], [(name, [getter(row) for row in selected]) for name, getter in series_spec], path)
        outputs.append(path)
    return outputs
