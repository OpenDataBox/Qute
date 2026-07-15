# Qute completion audit

This audit maps the requested framework requirements to authoritative local evidence. “Verified” means the
behavior is covered by executable tests or generated benchmark artifacts; it does not imply hardware speedup.

| Requirement | Status | Evidence |
|---|---|---|
| Classical authoritative source and exact oracle | Verified | `classical_executor.py`; C0 and cross-policy agreement tests. |
| Quantum/hybrid results never silently presented as exact SQL | Verified | `QuteEngine` result types, validation and fallback tests. |
| Quality/resource contract and feasibility gates | Verified | `contracts.py`, `feasibility.py`, depth/qubit/quality tests and sweeps. |
| Complete `T_e2e` decomposition | Verified | Timing trace test, raw JSON traces, CSV and Markdown breakdown. |
| Stable task/result/plan/trace/fallback/artifact models | Verified | `qute/api`; JSON serialization tests. |
| QEXPECT/QMEASURE/QSIMILARITY/QESTIMATE | Verified offline | Ideal-backend operator tests. |
| C0/C1/C2/C3 configurable execution | Verified | Policy tests and cold workload policy matrix. |
| Five explainable optimizer strategies | Verified | Strategy tests and benchmark strategy workload. |
| Ideal simulator without credentials | Verified | Offline unit and smoke benchmark. |
| Noisy simulator and injected degradation | Verified | Noisy feasibility test and 125-run noisy benchmark. |
| Optional OriginQ/pyQPanda adapter | Local fallback and SDK preflight verified | An async candidate job emits a `U3 + CZ` Grover-probe IR and successfully compiles/runs through the adapter's local fallback. The pyQPanda3 0.4.0 environment imports after installing `libidn2`, `openssl@3`, and `zstd`; SDK preflight discovers the configured Wukong topology. |
| Safe backend/depth/qubit/quality fallback | Verified | Failure-injection tests and structured fallback traces. |
| Versioned cache lifecycle and source-scoped invalidation | Verified | Artifact transition and automatic invalidation tests. |
| Compatible-task batching and amortization metrics | Verified | Batch scheduler test and `batch_metrics.json`. |
| TN-Page formal adapter and version binding | Verified offline | `TNPageTaskAdapter` and mismatch rejection test. |
| Native/TN ablation with guarded narrative | Verified offline | Metrics, plot, and `tn_ablation_assessment.json`. |
| Cold/warm/failure workloads | Verified | Benchmark runner and raw traces. |
| Reproducible config, seed, versions, backend/noise metadata | Verified | Benchmark `config.json` and `dataset_metadata.json`. |
| Raw traces, aggregate metrics, calibration and reports | Verified | JSONL, CSV, summary, calibration, report and eight SVG plots. |
| Structured execution logging | Verified | `StructuredLogger` and benchmark `execution.log.jsonl`. |
| PostgreSQL PGXS build/load regression | Verified on PostgreSQL 16.14 | Official source SHA-256 verified; isolated build succeeded; `QuantumDBScan` executed exact filters/aggregates; PGXS `installcheck` passed. Deployment requires `shared_preload_libraries`. |
| PostgreSQL extension upgrade path | Verified on PostgreSQL 16.14 | Temporary cluster created `0.1.0`, upgraded to `0.1.1`, and completed candidate, fallback, and job-audit checks. |
| PostgreSQL read-only and sidecar SQL APIs | Verified locally | All four write operations rejected; explain/submit/status/result completed over Unix socket with unwrapped results. Unqualified SQL relation names resolve a registered `schema.table` snapshot only when the sidecar has exactly one matching suffix; ambiguous names remain fallback-only. |
| Durable cancellation semantics | Verified locally | SQLite conditional state transitions ensure a late provider failure or completion cannot replace `cancelled`; unit tests cover both service and store races. |
| Candidate RID pushdown with exact PostgreSQL recheck | Verified on PostgreSQL 16.14 | Candidate filtering requires a complete classical-snapshot *superset*, matching snapshot/checksum, recheck, and the `bool/int2/int4/int8` equality scope. A 600-row paged upload produced two candidates and `{1,3}`; checksum mismatch used native fallback and returned `{1,3}`. Text/range/type-sensitive predicates remain advisory-only. |
| Routed TN/Grover candidate probes | Verified locally; advisory-only | Async routes build a real `TNCompute` MPS page and/or execute an ideal-simulator Grover-style `QMEASURE` probe. `run_qpanda_probe=true` uses the pyQPanda3-compatible IR adapter in local fallback mode. Tests assert that probes cannot mutate candidate keys; no Wukong credit is used by default. |
| Integrated hybrid TN + Qute validation | Verified locally and through PostgreSQL 16 | `/*+ QDB_HYBRID */` forces a bounded TN-page and ideal Grover telemetry on the same immutable snapshot. Optional `run_qute_validation=true` runs QuteEngine C0 over the parsed predicates and records its exact count separately. The temporary PostgreSQL 16 smoke created a registered eight-row table, submitted a hybrid SQL job, reported all of `tn_page`, `ideal_qmeasure`, `qute_engine`, and `postgres_extension` as `used`, and `QuantumDBScan` rechecked the sole candidate to exact result `{0}`. |
| Wukong real-device preflight/execution | Verified for the bounded hardware probe | An explicitly authorized `WK_C180` preflight succeeded. A 256-shot, one-iteration `grover-oracle-diffuser-v1` run over a registered SQLite snapshot returned `JobStatus.FINISHED`, binary counts summing to 256, and 88 observations of the predeclared `0x0` target (34.4%, 2.75× the 12.5% uniform baseline; Wilson 95% interval 28.8%–40.4%). A second 256-shot two-iteration run returned 77 target observations (30.1%, 2.41× uniform); its additional CZ depth did not improve the observed rate. The new guarded PostgreSQL hybrid script is ready for one full-stack submission but has not been run automatically. |

## Verification commands

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
python3 -m qute.benchmark.runner --config qute/benchmark/configs/smoke.json --output /tmp/qute-smoke
python3 -m qute.benchmark.runner --config qute/benchmark/configs/noisy.json --output /tmp/qute-noisy
```

Local completion is therefore proven for the backend-neutral Qute framework and PostgreSQL 16 integration.
Wukong Grover-amplification acceptance still requires a valid credential and an explicitly authorized hardware run
whose marked-state counts can be independently checked; it is not inferred from local simulation or a finished job status.
