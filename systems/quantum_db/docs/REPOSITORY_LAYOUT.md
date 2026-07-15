# Repository layout and Git policy

`storage/` is the maintained implementation. The historical `storage-main 2/` copy is not maintained and must not be
included in new commits.

| Path | Purpose | Policy |
|---|---|---|
| `qdb/` | Sidecar, jobs, routing, candidate contract, large-scale benchmark | Commit |
| `pg_extension/` | PostgreSQL 16 PGXS extension and SQL migrations | Commit source and SQL; ignore binaries |
| `qute/` | Query policies and simulator backends | Commit |
| `data_plane/`, `control_plane/`, `interface/`, `protocol/`, `infra/` | Runtime integration layers | Commit |
| `scripts/`, `tests/`, `config/`, `docs/` | Reproducible commands, tests, examples, documentation | Commit |
| `outputs/`, `results/`, `artifacts/` | Generated state and reports | Ignore; curate summaries only |
| `train-test-data/` | Large research corpus | Keep outside normal Git or use Git LFS |

Before a public push, remove already-tracked caches, generated binaries, duplicate copies, and large corpora from the
Git index while preserving local files. Review that index cleanup as a separate commit.
