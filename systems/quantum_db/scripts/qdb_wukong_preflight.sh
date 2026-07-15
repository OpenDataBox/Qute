#!/usr/bin/env bash
# Run a non-submitting Wukong capability preflight.  The credential is read
# exclusively from the caller's process environment and is never persisted.
set -euo pipefail

: "${ORIGINQC_API_KEY:?Set ORIGINQC_API_KEY in the shell before running this script.}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="${QDB_PYTHON:-python3}"
BACKEND="${QDB_QCLOUD_BACKEND:-WK_C180}"
WORKDIR="$(mktemp -d /tmp/qdb-wukong-preflight.XXXXXX)"
SOCKET="$WORKDIR/qdb.sock"
STATE="$WORKDIR/jobs.sqlite3"
PID=""

cleanup() {
  if [[ -n "$PID" ]]; then kill "$PID" 2>/dev/null || true; wait "$PID" 2>/dev/null || true; fi
  rm -rf "$WORKDIR"
}
trap cleanup EXIT

(
  cd "$ROOT"
  PYTHONDONTWRITEBYTECODE=1 QDB_QCLOUD_BACKEND="$BACKEND" "$PYTHON" -m qdb.server --socket "$SOCKET" --state "$STATE"
) >"$WORKDIR/sidecar.log" 2>&1 &
PID="$!"
for _ in $(seq 1 100); do [[ -S "$SOCKET" ]] && break; sleep 0.02; done
if [[ ! -S "$SOCKET" ]]; then sed -E 's/[A-Za-z0-9]{32,}/[REDACTED]/g' "$WORKDIR/sidecar.log" >&2; exit 1; fi

QDB_SOCKET="$SOCKET" PYTHONPATH="$ROOT" "$PYTHON" -c '
import os
from qdb.client import call
print(call(os.environ["QDB_SOCKET"], "hardware.preflight", {"allow_hardware": True}))
'
