PYTHON ?= python3

.PHONY: test sidecar large-scale pg-smoke pg-hybrid

test:
	$(PYTHON) -m unittest discover -s tests -v

sidecar:
	$(PYTHON) -m qdb.server --socket $${QDB_SOCKET:-/tmp/qdb.sock} --state $${QDB_STATE:-outputs/qdb_jobs.sqlite3}

large-scale:
	$(PYTHON) scripts/qdb_large_scale_benchmark.py --sizes $${QDB_SIZES:-10000,100000,1000000} --output $${QDB_OUTPUT:-outputs/qdb_large_scale}

pg-smoke:
	PG_CONFIG=$${PG_CONFIG:-pg_config} bash scripts/qdb_postgres_e2e_smoke.sh

pg-hybrid:
	PG_CONFIG=$${PG_CONFIG:-pg_config} bash scripts/qdb_postgres_hybrid_probe.sh
