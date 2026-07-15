#!/usr/bin/env bash
# Submit one configurable-shot Wukong Grover probe and wait for the returned measurement result.
set -euo pipefail
: "${ORIGINQC_API_KEY:?Set ORIGINQC_API_KEY in the shell before running this script.}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; PYTHON="${QDB_PYTHON:-python3}"
SHOTS="${QDB_WUKONG_SHOTS:-64}"; ITERATIONS="${QDB_GROVER_ITERATIONS:-2}"
USE_STORAGE="${QDB_PROBE_STORAGE:-0}"
COMPONENTS="${QDB_PROBE_COMPONENTS:-quantum}"
USE_QUTE="${QDB_PROBE_QUTE:-0}"
[[ "$SHOTS" =~ ^[1-9][0-9]*$ ]] || { echo "QDB_WUKONG_SHOTS must be a positive integer" >&2; exit 2; }
[[ "$ITERATIONS" == "1" || "$ITERATIONS" == "2" ]] || { echo "QDB_GROVER_ITERATIONS must be 1 or 2" >&2; exit 2; }
[[ "$USE_STORAGE" == "0" || "$USE_STORAGE" == "1" ]] || { echo "QDB_PROBE_STORAGE must be 0 or 1" >&2; exit 2; }
[[ "$COMPONENTS" == "quantum" || "$COMPONENTS" == "hybrid" ]] || { echo "QDB_PROBE_COMPONENTS must be quantum or hybrid" >&2; exit 2; }
[[ "$USE_QUTE" == "0" || "$USE_QUTE" == "1" ]] || { echo "QDB_PROBE_QUTE must be 0 or 1" >&2; exit 2; }
WORKDIR="$(mktemp -d /tmp/qdb-wukong-probe.XXXXXX)"; SOCKET="$WORKDIR/qdb.sock"; PID=""
cleanup() { [[ -n "$PID" ]] && kill "$PID" 2>/dev/null || true; [[ -n "$PID" ]] && wait "$PID" 2>/dev/null || true; rm -rf "$WORKDIR"; }
trap cleanup EXIT
(
  cd "$ROOT"
  PYTHONDONTWRITEBYTECODE=1 QDB_QCLOUD_BACKEND="${QDB_QCLOUD_BACKEND:-WK_C180}" "$PYTHON" -m qdb.server --socket "$SOCKET" --state "$WORKDIR/jobs.sqlite3"
) >"$WORKDIR/sidecar.log" 2>&1 & PID="$!"
for _ in $(seq 1 100); do [[ -S "$SOCKET" ]] && break; sleep 0.02; done
[[ -S "$SOCKET" ]] || { sed -E 's/[A-Za-z0-9]{32,}/[REDACTED]/g' "$WORKDIR/sidecar.log" >&2; exit 1; }
QDB_SOCKET="$SOCKET" QDB_WUKONG_SHOTS="$SHOTS" QDB_GROVER_ITERATIONS="$ITERATIONS" QDB_PROBE_STORAGE="$USE_STORAGE" QDB_PROBE_COMPONENTS="$COMPONENTS" QDB_PROBE_QUTE="$USE_QUTE" PYTHONPATH="$ROOT" "$PYTHON" -c '
import hashlib
import json
import os
from qdb.client import call
hybrid = os.environ["QDB_PROBE_COMPONENTS"] == "hybrid"
rows = [{"key": n, "values": {"flag": n == 0, "bucket": "target" if n == 0 else "other"}} for n in range(8)]
sql = ("/*+ QDB_HYBRID */ SELECT * FROM qdb_probe WHERE flag = true AND bucket = " + chr(39) + "target" + chr(39)
       if hybrid else "/*+ QDB_QUANTUM */ SELECT * FROM qdb_probe WHERE flag = true")
params = {
    "sql": sql,
    "shots": int(os.environ["QDB_WUKONG_SHOTS"]), "hardware_grover_iterations": int(os.environ["QDB_GROVER_ITERATIONS"]),
    "run_qpanda_probe": True, "wait_for_hardware_result": True,
    "allow_hardware": True,
    "wait": True, "timeout_ms": 600000,
}
if os.environ["QDB_PROBE_QUTE"] == "1":
    params["run_qute_validation"] = True
if os.environ["QDB_PROBE_STORAGE"] == "1":
    checksum = hashlib.md5(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    call(os.environ["QDB_SOCKET"], "dataset.register", {
        "relation": "qdb_probe", "snapshot_version": "probe-v1", "key_column": "id",
        "artifact_checksum": checksum, "rows": rows,
    })
    params["snapshot_version"] = "probe-v1"
else:
    params["rows"] = rows
submitted = call(os.environ["QDB_SOCKET"], "submit", params, timeout=660.0)
result = call(os.environ["QDB_SOCKET"], "result", {"job_id": submitted["job_id"]}, timeout=60.0)
probe = result["result"]["accelerator"]["qpanda3"]
counts, metadata = probe["counts"], probe["metadata"]
target = str(metadata.get("expected_marked_state", ""))
target_count = int(counts.get(target, 0)) if target else 0
observed_shots = sum(int(value) for value in counts.values())
analysis = {}
if target and observed_shots:
    probability = target_count / observed_shots
    # Wilson 95% interval is well behaved for the small-shot probe.
    z = 1.959963984540054
    denominator = 1 + z * z / observed_shots
    centre = (probability + z * z / (2 * observed_shots)) / denominator
    margin = z * ((probability * (1 - probability) / observed_shots + z * z / (4 * observed_shots * observed_shots)) ** 0.5) / denominator
    uniform_probability = 1 / len(counts) if counts else 0.0
    analysis = {
        "target_state": target, "target_count": target_count, "target_probability": probability,
        "target_wilson_95": [max(0.0, centre - margin), min(1.0, centre + margin)],
        "uniform_probability": uniform_probability,
        "enrichment_vs_uniform": probability / uniform_probability if uniform_probability else None,
    }
print({"job_id": submitted["job_id"], "shots": probe["shots"], "counts": counts,
       "target_analysis": analysis, "metadata": metadata})
'
