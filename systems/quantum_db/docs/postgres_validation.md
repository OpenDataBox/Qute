# PostgreSQL 16.14 validation record

Validation date: 2026-07-08. PostgreSQL 16.14 source was downloaded from the official distribution site and
verified using its published SHA-256 file. It was configured and installed only under `/tmp/pgsql16` with ICU,
readline, and zlib disabled.

Verified outcomes:

- PGXS C compilation completed without warnings after final changes.
- `shared_preload_libraries=quantum_db` installed the planner hook in a fresh backend session.
- `EXPLAIN (COSTS OFF)` selected `Custom Scan (QuantumDBScan)` for a registered table.
- Equality filtering and `COUNT(*)` returned the classical PostgreSQL result.
- INSERT, UPDATE, DELETE, and TRUNCATE were all rejected for a registered dataset; data remained unchanged.
- `make installcheck` passed the `quantum_db` pg_regress test.
- With the Python sidecar running, `qdb_explain`, `qdb_submit`, `qdb_status`, and `qdb_result` succeeded across
  the Unix socket. SQL wrappers returned the unwrapped business result and preserved `requires_recheck=true`.

The temporary PostgreSQL server and sidecar were stopped after verification. No system PostgreSQL installation
or cloud credential was modified.

## Candidate-RID end-to-end validation

On 2026-07-14, PostgreSQL 16.14 was rebuilt in `/tmp`, the extension was compiled with that isolated PGXS toolchain,
and a temporary preloaded cluster was used with a local `0600` Unix-socket sidecar. Registering a 600-row `orders`
table synchronized its immutable snapshot through a two-pass streaming scan and three 256-row-or-smaller pages, marked it `artifact_status=ready`,
and recorded a versioned `quantum_index` artifact checksum. `EXPLAIN ANALYZE` for the supported `int4` equality
filter reported:

```text
Custom Scan (QuantumDBScan)
  Quantum DB candidate source: sidecar snapshot
  Quantum DB candidate keys: 2
```

PostgreSQL then returned `{1,3}` after original predicate recheck. After an intentional checksum mismatch, the same
plan reported `Quantum DB candidate source: PostgreSQL fallback`, removed 598 rows through native filtering, and
still returned `{1,3}`. This verifies that an unavailable or stale sidecar cannot produce an incorrect SQL result.

The end-to-end smoke also replaces the sidecar dataset record with the same rows but a different artifact checksum.
The extension rejects that candidate contract, reports `Quantum DB candidate source: PostgreSQL fallback`, and
returns `{1,3}`. Candidate filtering is therefore conditioned on complete classical-snapshot-superset provenance,
matching snapshot version/checksum, `requires_recheck=true`, and the explicitly supported built-in bool/integer
equality semantic scope. Text/collated, range, numeric, temporal, and expression predicates are deliberately
advisory-only and fall back to PostgreSQL.

Registration also rejected a table with a `NULL` key and a 1024-byte textual key. This is intentional: the Custom
Scan stores candidate key output in a bounded 1024-byte hash entry, so accepting unrepresentable keys could allow a
candidate set to omit a real tuple before PostgreSQL recheck.

The smoke also submitted a sidecar job through `qdb_submit` and read it in a subsequent SQL command. The matching
`qdb.jobs` row contained `status=succeeded` and the normalized SQL request, confirming SQL-side job audit mirroring.

The same temporary-cluster script created extension `0.1.0`, executed `ALTER EXTENSION quantum_db UPDATE TO
'0.1.1'`, verified the installed version, and then completed both the normal candidate and checksum-mismatch
fallback checks. This validates the local upgrade path.

## pyQPanda3 preflight

The published pyQPanda3 0.4.0 CPython 3.11 macOS arm64 wheel was installed into the isolated
`/tmp/qdb-pyqpanda-env` environment. Import stopped before SDK initialization because the wheel links to
`/opt/homebrew/opt/libidn2/lib/libidn2.0.dylib`, which is not present on this machine. No credential was found,
and no Wukong request was made. The application-level adapter converts an SDK import/runtime failure into its
configured local fallback; real-device acceptance remains an environment-gated test.
