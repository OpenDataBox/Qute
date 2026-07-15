# Quantum DB

Quantum DB is a research prototype that keeps PostgreSQL authoritative while using a local Python sidecar for TN and
quantum candidate telemetry. Quantum/TN outputs are advisory only; PostgreSQL rechecks the original predicates before
returning SQL rows.

## Components

- `qdb/`: Unix-socket sidecar, relational IR, routing, jobs, candidate contract, and large-scale benchmark.
- `pg_extension/`: PostgreSQL 16 PGXS extension and `QuantumDBScan` custom scan.
- `qute/`: C0–C3 query execution contracts and simulator backends.
- `data_plane/`, `control_plane/`, `interface/`, `protocol/`, `infra/`: TN/quantum and integration layers.
- `scripts/`, `tests/`, `config/`, `docs/`: reproducible entry points, regression tests, examples, and evidence.

Detailed Git policy: [docs/REPOSITORY_LAYOUT.md](docs/REPOSITORY_LAYOUT.md).

## Quick start

Python 3.11+ is required. The base project has no mandatory third-party Python dependency; pyQPanda3 is optional for
Wukong execution.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
make test
```

Start the sidecar locally:

```bash
qdb-sidecar --socket /tmp/qdb.sock --state outputs/qdb_jobs.sqlite3
```

Run the no-credential smoke tests:

```bash
python3 scripts/qdb_e2e_smoke.py
python3 scripts/qdb_large_scale_benchmark.py --sizes 10000,100000,1000000 --output outputs/qdb_large_scale
```

The large-scale report uses exact streaming traversal as its authority and reports sampling/HLL/TN estimates
separately.

## PostgreSQL

Build the extension using PostgreSQL 16 development headers:

```bash
make -C pg_extension PG_CONFIG=/path/to/pg_config
make -C pg_extension install PG_CONFIG=/path/to/pg_config
PG_CONFIG=/path/to/pg_config make pg-smoke
```

Configure PostgreSQL with:

```conf
shared_preload_libraries = 'quantum_db'
quantum_db.socket_path = '/tmp/qdb.sock'
```

Registered datasets reject `INSERT`, `UPDATE`, `DELETE`, and `TRUNCATE` until unregistered.

## Wukong

Never commit `ORIGINQC_API_KEY`, `.env`, SQLite state, native binaries, or generated hardware output. Export the token
only in the sidecar shell:

```bash
export ORIGINQC_API_KEY='<set only in your shell>'
export QDB_PYTHON=/path/to/pyqpanda-env/bin/python
export QDB_QCLOUD_BACKEND=WK_C180
bash scripts/qdb_wukong_preflight.sh
```

The explicit hardware path is:

```bash
export QDB_ALLOW_HARDWARE=1
PG_CONFIG=/path/to/pg_config make pg-hybrid
```

It requires a finished QCloud job, a cloud job ID, binary counts, and a counts total equal to the shot count.

## Upload checklist

1. Run `make test` and `git diff --check`.
2. Stage only source, tests, docs, configuration examples, and PostgreSQL SQL/C files.
3. Keep the large `train-test-data/` corpus outside ordinary Git or use Git LFS.
4. Do not add `storage-main 2/`.
5. Add a license before making a public repository; no license is assumed here.
