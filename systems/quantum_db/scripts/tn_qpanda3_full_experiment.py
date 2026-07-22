from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


from interface.cdk_service import CdkTNQuantumService, TNBuildRequest


def load_rows(path: Path, limit: int) -> list[list[float]]:
    out: list[list[float]] = []
    with path.open("r", encoding="utf-8") as f:
        r = csv.reader(f)
        for row in r:
            try:
                out.append([float(v) for v in row])
            except ValueError:
                continue
            if len(out) >= limit:
                break
    return out


def run_mode(service: CdkTNQuantumService, mode: str, dataset: str, samples: list[list[float]], shots: int) -> dict:
    req = TNBuildRequest(dataset=f"{dataset}:{mode}", samples=samples, tn_mode=mode, shots=shots)
    return service.invoke(req)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run full TN->Qpanda3 noise-sim experiment for 3 modes")
    ap.add_argument("--csv", default="train-test-data/SyntheticDataset/cols_8_distinct_10000_corr_8_skew_15.csv")
    ap.add_argument("--limit", type=int, default=1024)
    ap.add_argument("--shots", type=int, default=0, help="0 means use config file default")
    ap.add_argument("--config", default="config/tn_quantum_experiment.json")
    ap.add_argument("--out", default="artifacts/tn_qpanda3_full_experiment.json")
    args = ap.parse_args()

    samples = load_rows(Path(args.csv), args.limit)
    service = CdkTNQuantumService(config_path=args.config)
    result = {
        "dataset": args.csv,
        "rows": len(samples),
        "modes": {
            "mps_linear": run_mode(service, "mps_linear", "exp", samples, args.shots or None),
            "tree": run_mode(service, "tree", "exp", samples, args.shots or None),
            "native_mapping": run_mode(service, "native_mapping", "exp", samples, args.shots or None),
        },
    }
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
