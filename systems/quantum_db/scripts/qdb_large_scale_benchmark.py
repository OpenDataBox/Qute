#!/usr/bin/env python3
"""Run reproducible large-scale traversal, cardinality, and sampling experiments."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from qdb.large_scale import BenchmarkConfig, run_large_scale_benchmark, write_report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", default="10000,100000,1000000", help="comma-separated row counts")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--reservoir-size", type=int, default=8192)
    parser.add_argument("--tn-train-samples", type=int, default=2048)
    parser.add_argument("--tn-draws", type=int, default=1024)
    parser.add_argument("--hll-precision", type=int, default=12)
    parser.add_argument("--output", default="outputs/qdb_large_scale")
    args = parser.parse_args()
    sizes = tuple(int(part) for part in args.sizes.split(",") if part.strip())
    report = run_large_scale_benchmark(BenchmarkConfig(
        sizes=sizes, seed=args.seed, reservoir_size=args.reservoir_size,
        tn_train_samples=args.tn_train_samples, tn_draws=args.tn_draws, hll_precision=args.hll_precision,
    ))
    json_path, markdown_path = write_report(report, Path(args.output))
    print({"report_json": str(json_path), "report_markdown": str(markdown_path), "sizes": list(sizes)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
