#!/usr/bin/env bash
# Run the complete local PostgreSQL -> Custom Scan -> sidecar -> PostgreSQL recheck path.
# This intentionally uses only a temporary cluster and the qpanda3-sim/offline candidate route.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PG_CONFIG="${PG_CONFIG:-pg_config}"
PG_BIN="$($PG_CONFIG --bindir)"
# sockaddr_un paths are short; do not inherit a long per-user TMPDIR here.
WORKDIR="$(mktemp -d /tmp/qdb-pg-e2e.XXXXXX)"
SOCKET_DIR="$WORKDIR/pgsocket"
PGDATA="$WORKDIR/pgdata"
QDB_SOCKET="$WORKDIR/qdb.sock"
STATE="$WORKDIR/jobs.sqlite3"
PORT="${QDB_PG_PORT:-55432}"
SIDECAR_PID=""

cleanup() {
  if [[ -n "$SIDECAR_PID" ]]; then
    kill "$SIDECAR_PID" 2>/dev/null || true
    wait "$SIDECAR_PID" 2>/dev/null || true
  fi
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
  PYTHONDONTWRITEBYTECODE=1 python3 -m qdb.server --socket "$QDB_SOCKET" --state "$STATE"
) >"$WORKDIR/sidecar.log" 2>&1 &
SIDECAR_PID="$!"
for _ in $(seq 1 100); do
  [[ -S "$QDB_SOCKET" ]] && break
  if ! kill -0 "$SIDECAR_PID" 2>/dev/null; then
    cat "$WORKDIR/sidecar.log" >&2
    exit 1
  fi
  sleep 0.02
done
if [[ ! -S "$QDB_SOCKET" ]]; then
  echo "sidecar did not create its Unix socket" >&2
  exit 1
fi
"$PG_BIN/pg_ctl" -D "$PGDATA" -l "$WORKDIR/postgres.log" start >/dev/null

"$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -h "$SOCKET_DIR" -p "$PORT" -d postgres <<'SQL'
CREATE EXTENSION quantum_db VERSION '0.1.0';
ALTER EXTENSION quantum_db UPDATE TO '0.1.1';
SELECT extversion = '0.1.1' AS extension_upgraded FROM pg_extension WHERE extname = 'quantum_db';
CREATE TABLE unsafe_keys(key_text text, value integer);
INSERT INTO unsafe_keys VALUES (NULL, 1), (repeat('x', 1024), 2);
DO $$ BEGIN
  PERFORM qdb_register_dataset('unsafe_keys', 'key_text', ARRAY['value']);
  RAISE EXCEPTION 'unsafe key registration unexpectedly succeeded';
EXCEPTION WHEN SQLSTATE '22023' THEN NULL;
END $$;
CREATE TABLE orders(id bigint PRIMARY KEY, region text NOT NULL, amount integer NOT NULL);
INSERT INTO orders
SELECT i, CASE WHEN i IN (1,3) THEN 'east' ELSE 'west' END, CASE WHEN i IN (1,3) THEN 10 ELSE 15 END
FROM generate_series(1,600) AS i;
SELECT qdb_register_dataset('orders', 'id', ARRAY['region','amount']) IS NOT NULL AS registered;
SELECT kind, version IS NOT NULL AS versioned, checksum IS NOT NULL AS checksummed FROM qdb.artifacts;
CREATE TEMP TABLE qdb_smoke_submit AS
SELECT qdb_submit('SELECT * FROM orders WHERE region = ''east''', '{"wait":true,"timeout_ms":1000}'::jsonb) AS response;
SELECT j.status AS mirrored_job_status, j.request->>'sql' AS mirrored_sql
FROM qdb_smoke_submit AS s JOIN qdb.jobs AS j ON j.job_id=(s.response->>'job_id')::uuid;

-- One local, same-job integration of all software layers.  It deliberately
-- omits allow_hardware, so a configured QCloud credential cannot consume quota:
-- the Grover telemetry is ideal/local while TN, Qute C0, and PostgreSQL all run.
CREATE TABLE qdb_hybrid_probe(id bigint PRIMARY KEY, flag boolean NOT NULL, segment integer NOT NULL);
INSERT INTO qdb_hybrid_probe
SELECT i, i = 0, CASE WHEN i = 0 THEN 1 ELSE 0 END FROM generate_series(0, 7) AS i;
SELECT qdb_register_dataset('qdb_hybrid_probe', 'id', ARRAY['flag','segment']) IS NOT NULL AS hybrid_registered;
CREATE TEMP TABLE qdb_hybrid_submit AS
SELECT qdb_submit(
    '/*+ QDB_HYBRID */ SELECT * FROM qdb_hybrid_probe WHERE flag = true AND segment = 1',
    jsonb_build_object(
        'wait', true, 'timeout_ms', 1000, 'run_qpanda_probe', true, 'run_qute_validation', true,
        'execution_origin', 'postgres_extension',
        'snapshot_version', (SELECT snapshot_version FROM qdb.datasets WHERE relation_oid = 'qdb_hybrid_probe'::regclass)
    )
) AS response;
SELECT qdb_result((response->>'job_id')::uuid)->'result'->'accelerator'->'qpanda3'->'metadata'->'execution_components' AS hybrid_components
FROM qdb_hybrid_submit;
SELECT qdb_result((response->>'job_id')::uuid)->'result'->'qute_validation' AS hybrid_qute_validation
FROM qdb_hybrid_submit;
EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF, SUMMARY OFF)
SELECT array_agg(id ORDER BY id) FROM qdb_hybrid_probe WHERE flag = true AND segment = 1;
SELECT array_agg(id ORDER BY id) AS exact_result FROM qdb_hybrid_probe WHERE flag = true AND segment = 1;
SQL

# A candidate list without the PostgreSQL-recorded artifact checksum is advisory only.
# Replace the sidecar record with an intentionally mismatched checksum and prove that the
# Custom Scan falls back to native PostgreSQL filtering rather than risk a false negative.
SNAPSHOT_VERSION="$("$PG_BIN/psql" -X -At -h "$SOCKET_DIR" -p "$PORT" -d postgres -c "SELECT snapshot_version FROM qdb.datasets WHERE relation_oid = 'orders'::regclass")"
QDB_SOCKET="$QDB_SOCKET" SNAPSHOT_VERSION="$SNAPSHOT_VERSION" PYTHONPATH="$ROOT" python3 - <<'PY'
import os
from qdb.client import call

rows = [
    {"key": i, "values": {"region": "east" if i in (1, 3) else "west", "amount": 10 if i in (1, 3) else 15}}
    for i in range(1, 601)
]
call(os.environ["QDB_SOCKET"], "dataset.register", {
    "relation": "public.orders", "snapshot_version": os.environ["SNAPSHOT_VERSION"], "key_column": "id",
    "artifact_checksum": "0" * 32, "rows": rows,
})
PY

"$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -h "$SOCKET_DIR" -p "$PORT" -d postgres <<'SQL'
EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF, SUMMARY OFF)
SELECT array_agg(id ORDER BY id) FROM orders WHERE amount = 10;
SELECT array_agg(id ORDER BY id) AS exact_result_after_checksum_mismatch FROM orders WHERE amount = 10;
SQL
