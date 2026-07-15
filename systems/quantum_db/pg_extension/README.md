# Quantum DB PostgreSQL extension

Build against PostgreSQL 16 server headers:

```bash
make PG_CONFIG=/path/to/pg_config
make install PG_CONFIG=/path/to/pg_config
```

Add the following to `postgresql.conf` and restart PostgreSQL before using the extension:

```conf
shared_preload_libraries = 'quantum_db'
quantum_db.socket_path = '/run/quantum-db/qdb.sock'
quantum_db.timeout_ms = 30000
```

`shared_preload_libraries` is required because planner hooks are process-local; `CREATE EXTENSION` alone loads
the module only in the session executing that command. After restart, run `CREATE EXTENSION quantum_db` in each
database where metadata and SQL functions are needed.

The current extension version is `0.1.1`. Existing `0.1.0` installations must first install the matching shared
library and SQL files, restart PostgreSQL, then run:

```sql
ALTER EXTENSION quantum_db UPDATE TO '0.1.1';
```

The upgrade adds the artifact checksum gate and SQL job-audit mirroring. A backend still on the old table layout
falls back to native PostgreSQL scanning until the upgrade completes.

Run regression tests against an existing temporary server with:

```bash
PGHOST=/path/to/socket PGPORT=55432 make installcheck PG_CONFIG=/path/to/pg_config
```
