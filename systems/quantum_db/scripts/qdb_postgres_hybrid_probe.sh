#!/usr/bin/env bash
# Explicitly authorized full-stack probe:
# PostgreSQL dataset registration -> sidecar hybrid TN/Qute/Grover job -> PostgreSQL Custom Scan recheck.
# It creates a disposable PostgreSQL cluster and submits exactly one 3-qubit Wukong job.
set -euo pipefail

: "${ORIGINQC_API_KEY:?Set ORIGINQC_API_KEY in the shell before running this script.}"
: "${QDB_ALLOW_HARDWARE:?Set QDB_ALLOW_HARDWARE=1 to explicitly authorize this one Wukong submission.}"
[[ "$QDB_ALLOW_HARDWARE" == "1" ]] || { echo "QDB_ALLOW_HARDWARE must be exactly 1" >&2; exit 2; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="${QDB_PYTHON:-python3}"
PG_CONFIG="${PG_CONFIG:-pg_config}"
PG_BIN="$($PG_CONFIG --bindir)"
SHOTS="${QDB_WUKONG_SHOTS:-256}"
ITERATIONS="${QDB_GROVER_ITERATIONS:-1}"
PORT="${QDB_PG_PORT:-55434}"
[[ "$SHOTS" =~ ^[1-9][0-9]*$ ]] || { echo "QDB_WUKONG_SHOTS must be a positive integer" >&2; exit 2; }
[[ "$ITERATIONS" == "1" || "$ITERATIONS" == "2" ]] || { echo "QDB_GROVER_ITERATIONS must be 1 or 2" >&2; exit 2; }

WORKDIR="$(mktemp -d /tmp/qdb-pg-hybrid.XXXXXX)"
SOCKET_DIR="$WORKDIR/pgsocket"
PGDATA="$WORKDIR/pgdata"
QDB_SOCKET="$WORKDIR/qdb.sock"
STATE="$WORKDIR/jobs.sqlite3"
SIDECAR_PID=""

cleanup() {
  if [[ -n "$SIDECAR_PID" ]]; then kill "$SIDECAR_PID" 2>/dev/null || true; wait "$SIDECAR_PID" 2>/dev/null || true; fi
  if [[ -d "$PGDATA" ]]; then "$PG_BIN/pg_ctl" -D "$PGDATA" stop -m fast >/dev/null 2>&1 || true; fi
  rm -rf "$WORKDIR"
}
trap cleanup EXIT

make -C "$ROOT/pg_extension" install "PG_CONFIG=$PG_CONFIG"
mkdir -m 700 "$SOCKET_DIR"
"$PG_BIN/initdb" -D "$PGDATA" --no-locale -E UTF8 >/dev/null
cat >> "$PGDATA/postgresql.conf" <<EOF
shared_preload_libraries = 'quantum_db'
unix_socket_directories = '$SOCKET_DIR'
quantum_db.socket_path = '$QDB_SOCKET'
port = $PORT
EOF

(
  cd "$ROOT"
  PYTHONDONTWRITEBYTECODE=1 QDB_QCLOUD_BACKEND="${QDB_QCLOUD_BACKEND:-WK_C180}" "$PYTHON" -m qdb.server --socket "$QDB_SOCKET" --state "$STATE"
) >"$WORKDIR/sidecar.log" 2>&1 &
SIDECAR_PID="$!"
for _ in $(seq 1 100); do
  [[ -S "$QDB_SOCKET" ]] && break
  if ! kill -0 "$SIDECAR_PID" 2>/dev/null; then sed -E 's/[A-Za-z0-9]{32,}/[REDACTED]/g' "$WORKDIR/sidecar.log" >&2; exit 1; fi
  sleep 0.02
done
[[ -S "$QDB_SOCKET" ]] || { echo "sidecar did not create its Unix socket" >&2; exit 1; }
"$PG_BIN/pg_ctl" -D "$PGDATA" -l "$WORKDIR/postgres.log" start >/dev/null

"$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -h "$SOCKET_DIR" -p "$PORT" -d postgres \
  -v shots="$SHOTS" -v iterations="$ITERATIONS" <<'SQL'
CREATE EXTENSION quantum_db VERSION '0.1.1';
CREATE TABLE qdb_probe(id bigint PRIMARY KEY, flag boolean NOT NULL, segment integer NOT NULL);
INSERT INTO qdb_probe
SELECT n, n = 0, CASE WHEN n = 0 THEN 1 ELSE 0 END FROM generate_series(0, 7) AS n;
SELECT qdb_register_dataset('qdb_probe', 'id', ARRAY['flag','segment']) IS NOT NULL AS registered;

CREATE TEMP TABLE qdb_hybrid_job AS
SELECT qdb_submit(
  '/*+ QDB_HYBRID */ SELECT * FROM qdb_probe WHERE flag = true AND segment = 1',
  jsonb_build_object(
    'run_qpanda_probe', true,
    'run_qute_validation', true,
    'allow_hardware', true,
    'wait_for_hardware_result', true,
    'wait', true,
    'timeout_ms', 600000,
    'shots', :shots,
    'hardware_grover_iterations', :iterations,
    'execution_origin', 'postgres_extension')) AS response;

-- Fetch once, then make a finished QCloud measurement receipt a hard acceptance
-- condition.  The component trace alone is insufficient evidence of a real run.
CREATE TEMP TABLE qdb_hybrid_result AS
SELECT qdb_result((response->>'job_id')::uuid) AS response FROM qdb_hybrid_job;

SELECT response->'result'->'accelerator'->'qpanda3'->'metadata'->'execution_components'
  AS execution_components
FROM qdb_hybrid_result;
SELECT response->'result'->'qute_validation' AS qute_validation FROM qdb_hybrid_result;
SELECT jsonb_build_object(
    'execution_mode', response#>>'{result,accelerator,qpanda3,metadata,execution_mode}',
    'hardware_job_id', response#>>'{result,accelerator,qpanda3,metadata,job_id}',
    'status', response#>>'{result,accelerator,qpanda3,metadata,status}',
    'counts_source', response#>>'{result,accelerator,qpanda3,metadata,counts_source}',
    'shots', response#>'{result,accelerator,qpanda3,shots}',
    'counts', response#>'{result,accelerator,qpanda3,counts}',
    'expected_marked_state', response#>>'{result,accelerator,qpanda3,metadata,expected_marked_state}',
    'ideal_marked_probability', response#>'{result,accelerator,qpanda3,metadata,ideal_marked_probability}'
) AS wukong_measurement_receipt
FROM qdb_hybrid_result;
DO $$
DECLARE probe jsonb; observed_shots integer;
BEGIN
    SELECT response#>'{result,accelerator,qpanda3}' INTO probe FROM qdb_hybrid_result;
    IF COALESCE((probe->>'executed')::boolean, false) IS NOT TRUE THEN
        RAISE EXCEPTION 'Wukong probe did not execute: %', COALESCE(probe->>'reason', 'missing qpanda3 result');
    END IF;
    IF probe#>>'{metadata,execution_mode}' <> 'qcloud_sdk' THEN
        RAISE EXCEPTION 'expected qcloud_sdk execution, got %', probe#>>'{metadata,execution_mode}';
    END IF;
    IF probe#>>'{metadata,status}' <> 'JobStatus.FINISHED' OR COALESCE(probe#>>'{metadata,job_id}', '') = '' THEN
        RAISE EXCEPTION 'Wukong job did not finish with a cloud job id: %', probe->'metadata';
    END IF;
    IF probe#>>'{metadata,counts_source}' <> 'binary' THEN
        RAISE EXCEPTION 'Wukong did not return binary counts: %', probe->'metadata';
    END IF;
    SELECT COALESCE(sum(value::integer), 0) INTO observed_shots
    FROM jsonb_each_text(COALESCE(probe->'counts', '{}'::jsonb));
    IF observed_shots <> COALESCE((probe->>'shots')::integer, -1) OR observed_shots < 1 THEN
        RAISE EXCEPTION 'invalid Wukong counts: observed %, expected %', observed_shots, probe->>'shots';
    END IF;
END $$;
EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF, SUMMARY OFF)
SELECT id FROM qdb_probe WHERE flag = true AND segment = 1;
SELECT array_agg(id ORDER BY id) AS exact_postgres_result
FROM qdb_probe WHERE flag = true AND segment = 1;
SQL
