from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, Rectangle
from matplotlib.ticker import FormatStrFormatter, MaxNLocator


FACTORS = ("distribution_type", "distinct", "corr")
FACTOR_TITLES = {
    "distribution_type": "Distribution Type",
    "distinct": "Distinct Values",
    "corr": "Correlation",
}
MODE_ORDER = ("mps_linear", "tree", "native_mapping")
MODE_LABELS = {
    "mps_linear": "MPS-linear",
    "tree": "Tree",
    "native_mapping": "Native-binary",
}
MODE_INFO_COLORS = {
    "mps_linear": "#845ec2",
    "tree": "#ff6f91",
    "native_mapping": "#ffc75f",
}
MODE_AUX_COLORS = {
    "mps_linear": "#d65db1",
    "tree": "#ff9671",
    "native_mapping": "#f9f871",
}


def setup_style() -> None:
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 9,
            "axes.titlesize": 10,
            "axes.labelsize": 9,
            "legend.fontsize": 8,
            "xtick.labelsize": 8,
            "ytick.labelsize": 8,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.linewidth": 0.8,
            "grid.linewidth": 0.45,
            "grid.alpha": 0.35,
            "figure.facecolor": "white",
            "axes.facecolor": "white",
            "savefig.bbox": "tight",
            "savefig.pad_inches": 0.04,
        }
    )


def variant_value(record: dict[str, Any], factor: str) -> Any:
    return record["dataset"].get(factor, record["dataset"].get("path", ""))


def sort_values(values: set[Any]) -> list[Any]:
    return sorted(values, key=lambda x: (str(type(x)), x))


def mean(values: list[float]) -> float:
    return sum(values) / max(1, len(values))


def key_of(record: dict[str, Any]) -> tuple[str, str, str]:
    return (record["factor"], record["dataset"]["path"], record["tn_mode"])


def dataset_label(record: dict[str, Any]) -> str:
    dataset = record["dataset"]
    dist = dataset.get("distribution_type", "data")
    header = "nh" if dataset.get("header_mode") == "nohead" else "h"
    return (
        f"{dist}|cols{dataset.get('cols')}|d{dataset.get('distinct')}|"
        f"c{dataset.get('corr')}|s{dataset.get('skew')}|{header}"
    )


def compact_count(value: Any) -> str:
    try:
        numeric = int(value)
    except (TypeError, ValueError):
        return str(value)
    if numeric >= 1000 and numeric % 1000 == 0:
        return f"{numeric // 1000}k"
    return str(numeric)


def dataset_axis_label(label: str) -> str:
    tokens = label.split("|")
    if len(tokens) != 6:
        return label
    dist, cols, distinct, corr, skew, header = tokens
    dist_short = {"uniform": "Uni", "skewed": "Skew"}.get(dist, dist)
    header_short = header.upper()
    cols_short = cols.removeprefix("cols")
    distinct_short = compact_count(distinct.removeprefix("d"))
    corr_short = corr.removeprefix("c")
    skew_short = skew.removeprefix("s")
    return f"{dist_short} / {header_short}\nCol{cols_short} D{distinct_short} C{corr_short} S{skew_short}"


def include_in_figures(record: dict[str, Any]) -> bool:
    dataset = record["dataset"]
    return int(dataset.get("distinct", -1)) != 100 and int(dataset.get("cols", -1)) != 4


def slugify(text: str) -> str:
    safe = []
    for ch in text.lower():
        safe.append(ch if ch.isalnum() else "_")
    return "_".join("".join(safe).split("_")).strip("_")


def infer_load_model(records: list[dict[str, Any]]) -> dict[str, Any]:
    first_by_mode = {mode: next((r for r in records if r["tn_mode"] == mode), None) for mode in MODE_ORDER}
    mps_qubits = int(first_by_mode["mps_linear"]["prepare"]["qubits"]) if first_by_mode["mps_linear"] else 0
    tree_qubits = int(first_by_mode["tree"]["prepare"]["qubits"]) if first_by_mode["tree"] else 0
    native_qubits = int(first_by_mode["native_mapping"]["prepare"]["qubits"]) if first_by_mode["native_mapping"] else 0
    qinfo = dict(first_by_mode["native_mapping"].get("qubit_load_info", {})) if first_by_mode["native_mapping"] else {}
    native_register_qubits = int(qinfo.get("native_register_qubits", 16))
    effective_scalar_count = int(qinfo.get("effective_scalar_count", max(1, native_qubits - native_register_qubits)))
    index_qubits = max(1, int(math.ceil(math.log2(max(2, effective_scalar_count)))))
    value_precision_qubits = int(qinfo.get("value_precision_qubits", max(0, native_register_qubits - index_qubits)))
    return {
        "effective_scalar_count": effective_scalar_count,
        "index_qubits": index_qubits,
        "value_precision_qubits": value_precision_qubits,
        "mps_streaming_qubits": mps_qubits,
        "tree_streaming_qubits": tree_qubits,
        "native_register_qubits": native_register_qubits,
        "native_qubits": native_qubits,
        "mode_depths": {
            mode: int(first_by_mode[mode]["prepare"]["gate_depth"]) if first_by_mode[mode] else None
            for mode in MODE_ORDER
        },
    }


def merge_completed_with_recalc(completed: dict[str, Any], recalc: dict[str, Any]) -> dict[str, Any]:
    by_key = {key_of(r): r for r in recalc["records"]}
    load_model = infer_load_model(recalc["records"])
    merged = json.loads(json.dumps(completed))
    for record in merged["records"]:
        other = by_key.get(key_of(record))
        if not other:
            continue
        mode = record["tn_mode"]
        materialized = load_model["effective_scalar_count"] if mode == "native_mapping" else 0
        record["metrics"] = other["metrics"]
        record["prepare"] = other["prepare"]
        record["hardware_cost"] = other["hardware_cost"]
        record["qubit_load_info"] = other.get("qubit_load_info", {})
        qinfo = dict(other.get("qubit_load_info", {}))
        record["compressed_table_load"] = {
            "encoding": "binary",
            "definition": (
                "mps_linear streams one tensor with site/physical/bond/value registers; "
                "tree adds frontier control for parallel merge; native_mapping materializes every compressed parameter"
            ),
            "effective_scalar_count": load_model["effective_scalar_count"],
            "index_qubits": load_model["index_qubits"],
            "value_precision_qubits": load_model["value_precision_qubits"],
            "mps_streaming_qubits": load_model["mps_streaming_qubits"],
            "tree_streaming_qubits": load_model["tree_streaming_qubits"],
            "native_register_qubits": load_model["native_register_qubits"],
            "materialized_table_qubits": materialized,
            "site_qubits": qinfo.get("site_qubits"),
            "phys_qubits": qinfo.get("phys_qubits"),
            "bond_qubits": qinfo.get("bond_qubits"),
            "information_qubits": qinfo.get("information_qubits"),
            "logical_auxiliary_qubits": qinfo.get("logical_auxiliary_qubits"),
            "core_load_summary": qinfo.get("core_load_summary"),
            "qubits": other["prepare"]["qubits"],
            "gate_depth": other["prepare"]["gate_depth"],
        }
    merged["compressed_table_recalculation"] = {
        "definition": (
            "MPS-linear streams the compressed TN-page table through site/physical/bond/value registers; "
            "tree adds frontier control qubits to support shallower parallel merging; native_mapping directly "
            "materializes the full compressed table."
        ),
        **load_model,
    }
    return merged


def aggregate_page_all(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        if not include_in_figures(r):
            continue
        grouped[dataset_label(r)].append(r)
    rows = []
    for label in sorted(grouped):
        rs = grouped[label]
        rows.append(
            {
                "variant": label,
                "fidelity": mean([float(r["metrics"]["fidelity"]) for r in rs]),
                "dense_compression": mean([float(r["metrics"]["dense_compression_ratio"]) for r in rs]),
            }
        )
    return rows


def aggregate_quantum_by_dataset(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        if not include_in_figures(r):
            continue
        grouped[(dataset_label(r), r["tn_mode"])].append(r)
    rows = []
    for v in sort_values({k[0] for k in grouped}):
        for mode in MODE_ORDER:
            rs = grouped.get((v, mode), [])
            if not rs:
                continue
            info_values = []
            aux_values = []
            total_values = []
            for r in rs:
                qinfo = dict(r.get("qubit_load_info", {}))
                hardware = dict(r.get("hardware_cost", {}))
                prepare_qubits = float(r["prepare"]["qubits"])
                physical_qubits = float(hardware.get("physical_qubits_used", prepare_qubits))
                routing_aux = max(0.0, physical_qubits - prepare_qubits)
                info = float(qinfo.get("information_qubits", prepare_qubits))
                logical_aux = float(qinfo.get("logical_auxiliary_qubits", 0.0))
                aux = logical_aux + routing_aux
                info_values.append(info)
                aux_values.append(aux)
                total_values.append(info + aux)
            rows.append(
                {
                    "variant": v,
                    "mode": mode,
                    "information_qubits": mean(info_values),
                    "auxiliary_qubits": mean(aux_values),
                    "qubits": mean(total_values),
                    "depth": mean([float(r["prepare"]["gate_depth"]) for r in rs]),
                }
            )
    return rows


def plot_page_all(records: list[dict[str, Any]], out_dir: Path) -> Path:
    rows = aggregate_page_all(records)
    labels = [dataset_axis_label(str(r["variant"])) for r in rows]
    x = list(range(len(rows)))
    fig, ax1 = plt.subplots(figsize=(7.2, 2.8), dpi=300)
    ax2 = ax1.twinx()
    fidelity_values = [r["fidelity"] for r in rows]
    dense_values = [r["dense_compression"] for r in rows]
    bars = ax1.bar(x, fidelity_values, width=0.58, color="#845ec2", label="Fidelity")
    ax2.plot(
        x,
        dense_values,
        color="#111111",
        marker="s",
        linewidth=1.5,
        markersize=4.5,
        markerfacecolor="white",
        markeredgecolor="#111111",
        markeredgewidth=0.8,
        label="Dense compression",
    )
    ax1.set_title("TN Page Build Across Datasets")
    ax1.set_ylabel("Fidelity")
    ax2.set_ylabel("Dense compression ratio")
    ax1.set_ylim(0.8, 1.0)
    ax1.set_yticks([round(0.8 + i * 0.04, 2) for i in range(6)])
    ax1.yaxis.set_major_formatter(FormatStrFormatter("%.2f"))
    if dense_values:
        dense_min = min(dense_values)
        dense_max = max(dense_values)
        if math.isclose(dense_min, dense_max):
            margin = max(abs(dense_min) * 0.06, 1.0)
        else:
            margin = (dense_max - dense_min) * 0.12
        ax2.set_ylim(max(0.0, dense_min - margin), dense_max + margin)
        ax2.yaxis.set_major_locator(MaxNLocator(nbins=5))
        ax2.yaxis.set_major_formatter(FormatStrFormatter("%.1f"))
    ax1.set_xticks(x, labels, rotation=-45, ha="left", rotation_mode="anchor")
    ax1.grid(axis="y")
    for bar, value in zip(bars, fidelity_values):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            min(value + 0.006, 0.995),
            f"{value:.3f}",
            ha="center",
            va="bottom",
            fontsize=5.8,
            color="#333333",
        )
    ax1.text(
        -0.055,
        -0.018,
        "//",
        transform=ax1.transAxes,
        ha="center",
        va="center",
        fontsize=9,
        color="#333333",
        clip_on=False,
    )
    h1, l1 = ax1.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax1.legend(h1 + h2, l1 + l2, frameon=False, loc="upper right", bbox_to_anchor=(1.0, 1.12))
    path = out_dir / "vldb_page_build_all_datasets.png"
    fig.savefig(path)
    plt.close(fig)
    return path


def plot_quantum_by_dataset(records: list[dict[str, Any]], out_dir: Path) -> list[Path]:
    rows = aggregate_quantum_by_dataset(records)
    variants = sort_values({r["variant"] for r in rows})
    lookup = {(r["variant"], r["mode"]): r for r in rows}
    paths: list[Path] = []
    for variant in variants:
        x = list(range(len(MODE_ORDER)))
        depth = [lookup[(variant, mode)]["depth"] for mode in MODE_ORDER]
        info_qubits = [lookup[(variant, mode)]["information_qubits"] for mode in MODE_ORDER]
        aux_qubits = [lookup[(variant, mode)]["auxiliary_qubits"] for mode in MODE_ORDER]
        fig, ax1 = plt.subplots(figsize=(4.25, 2.45), dpi=300)
        fig.subplots_adjust(right=0.70)
        ax2 = ax1.twinx()
        info_bars = ax1.bar(x, info_qubits, width=0.48, color=[MODE_INFO_COLORS[m] for m in MODE_ORDER], label="Information qubits")
        aux_bars = ax1.bar(x, aux_qubits, width=0.48, bottom=info_qubits, color=[MODE_AUX_COLORS[m] for m in MODE_ORDER], label="Auxiliary qubits")
        line = ax2.plot(x, depth, color="#333333", marker="o", linewidth=1.3, markersize=4, label="Gate depth")
        ax1.set_title(f"Quantum Load: {variant}")
        ax1.set_ylabel("Qubits")
        ax2.set_ylabel("Gate depth")
        ax1.set_xticks(x, [MODE_LABELS[m] for m in MODE_ORDER])
        ax1.grid(axis="y")
        handles = []
        labels = []
        for mode, info_bar, aux_bar in zip(MODE_ORDER, info_bars, aux_bars):
            handles.extend([info_bar, aux_bar])
            labels.extend([f"{MODE_LABELS[mode]} info", f"{MODE_LABELS[mode]} aux"])
        handles += line
        labels += ["Gate depth"]
        ax1.legend(
            handles,
            labels,
            frameon=False,
            framealpha=0.0,
            edgecolor="none",
            loc="upper left",
            bbox_to_anchor=(0.04, 0.98),
            ncols=2,
            fontsize=5.2,
        )
        path = out_dir / f"vldb_quantum_load_{slugify(variant)}.png"
        fig.savefig(path)
        plt.close(fig)
        paths.append(path)
    return paths


def plot_native_schematic(out_dir: Path, model: dict[str, Any]) -> Path:
    effective_scalars = int(model.get("effective_scalar_count", 0))
    native_qubits = int(model.get("native_qubits", 0))
    fig, ax = plt.subplots(figsize=(5.6, 2.4), dpi=300)
    ax.axis("off")
    boxes = [
        (0.04, 0.58, 0.22, 0.22, f"TN Page\n{effective_scalars} compact params"),
        (0.36, 0.63, 0.25, 0.18, "MPS stream\nsite/phys/bond/value"),
        (0.36, 0.23, 0.25, 0.18, f"Native materializes\n{effective_scalars} table qubits"),
        (0.74, 0.63, 0.20, 0.18, "Tree stream\nMPS + frontier"),
        (0.74, 0.23, 0.20, 0.18, f"Native load\n{native_qubits} qubits"),
    ]
    for x, y, w, h, text in boxes:
        ax.add_patch(Rectangle((x, y), w, h, linewidth=0.9, edgecolor="#333333", facecolor="#F7F7F7"))
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=8)
    arrows = [
        ((0.26, 0.69), (0.36, 0.72)),
        ((0.26, 0.69), (0.36, 0.32)),
        ((0.61, 0.72), (0.74, 0.72)),
        ((0.61, 0.32), (0.74, 0.32)),
    ]
    for a, b in arrows:
        ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=10, linewidth=0.9, color="#333333"))
    ax.text(0.5, 0.93, "Streaming TN Load vs. Native Table Materialization", ha="center", va="center", fontsize=10, weight="bold")
    ax.text(0.5, 0.08, "MPS and Tree use different streaming widths; native materializes all compact parameters", ha="center", fontsize=8)
    path = out_dir / "vldb_stream_vs_native_loading_schematic.png"
    fig.savefig(path)
    plt.close(fig)
    return path


def write_explanation(out: Path, merged: dict[str, Any], figures: list[Path]) -> None:
    lines = [
        "# Compressed Parameter Table Recalculation and VLDB Figures",
        "",
        "## Compression Definitions",
        "",
        "- `compression_ratio` is reported as compression benefit: `Bytes_raw / Bytes_compressed`; values greater than 1 mean the TN page is smaller than raw data.",
        "- `Bytes_compressed = 2 * (sum(physical_dims) + sum(retained_bond_ranks)) * 8`. The factor 2 accounts for retained value and compact index/metadata streams.",
        "- `dense_compression_ratio` uses the same benefit convention for the compact dense page plotted in the figures.",
        "- `dense_materialization_ratio` is kept only as a diagnostic for explicit dense MPS tensor expansion; it can be much larger than 1 and is not used as the compression result.",
        "",
        "## Why qubits were previously fixed at 48",
        "",
        "- The previous quantum IR mapped each TN site to `ceil(log2(phys_dim))` qubits. With `num_sites=16` and `phys_dim=8`, all modes used `16 * 3 = 48` data-loading qubits.",
        "- That was not a faithful native-mapping cost model: native did not materialize all compressed-table entries, so it was effectively under-loading the data.",
        "- The corrected IR gives MPS-linear and tree different streaming widths: MPS keeps site/physical/left-bond/right-bond/value registers; tree adds frontier control for lower-depth merging.",
        "- The corrected native mapping materializes the full compressed table: `effective_scalar_count` table qubits plus the same address/value register. In the representative page, this is `564 + 18 = 582` qubits.",
        "",
        "## Generated Figures",
    ]
    for p in figures:
        lines.append(f"- `{p}`")
    lines += [
        "",
        "## Recalculated Mode Costs",
        "| mode | information qubits | auxiliary qubits | total qubits | prepare depth | gate counts | routed depth |",
        "|---|---:|---:|---:|---:|---|---:|",
    ]
    for mode in MODE_ORDER:
        r = next(x for x in merged["records"] if x["tn_mode"] == mode)
        qinfo = dict(r.get("qubit_load_info", {}))
        prepare_qubits = int(r["prepare"]["qubits"])
        physical_qubits = int(r["hardware_cost"].get("physical_qubits_used", prepare_qubits))
        routing_aux = max(0, physical_qubits - prepare_qubits)
        info_qubits = int(qinfo.get("information_qubits", prepare_qubits))
        aux_qubits = int(qinfo.get("logical_auxiliary_qubits", 0)) + routing_aux
        lines.append(
            f"| {MODE_LABELS[mode]} | {info_qubits} | {aux_qubits} | {info_qubits + aux_qubits} | "
            f"{r['prepare']['gate_depth']} | `{json.dumps(r['prepare']['gate_counts'], sort_keys=True)}` | "
            f"{r['hardware_cost']['routed_depth']} |"
        )
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--complete", default="artifacts/tn_single_factor_qcloud_48jobs_complete.json")
    parser.add_argument("--recalc", default="artifacts/tn_single_factor_stream_vs_native_recalc.json")
    parser.add_argument("--out-json", default="artifacts/tn_single_factor_stream_vs_native_merged.json")
    parser.add_argument("--out-report", default="artifacts/tn_stream_vs_native_vldb_report.md")
    parser.add_argument("--fig-dir", default="artifacts/figures_vldb_stream_native")
    args = parser.parse_args()

    setup_style()
    completed = json.loads(Path(args.complete).read_text(encoding="utf-8"))
    recalc = json.loads(Path(args.recalc).read_text(encoding="utf-8"))
    merged = merge_completed_with_recalc(completed, recalc)
    Path(args.out_json).write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    fig_dir = Path(args.fig_dir)
    fig_dir.mkdir(parents=True, exist_ok=True)
    figures: list[Path] = []
    figures.append(plot_page_all(merged["records"], fig_dir))
    figures.extend(plot_quantum_by_dataset(merged["records"], fig_dir))
    figures.append(plot_native_schematic(fig_dir, merged["compressed_table_recalculation"]))
    write_explanation(Path(args.out_report), merged, figures)
    print(json.dumps({"figures": [str(p) for p in figures], "out_json": args.out_json, "out_report": args.out_report}, indent=2))


if __name__ == "__main__":
    main()
