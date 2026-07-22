# First-round delivery status

## 1. Completed

- Repository audit and architecture freeze.
- Stable request, task, result, quality, resource, plan, trace, fallback, timing, and artifact models.
- Ideal, noisy, and optional OriginQ backends behind one interface.
- C0 classical oracle, C1 manual hybrid, C2 static feasibility policy, and C3 adaptive cost policy.
- Exact classical, classical TN approximation, quantum/hybrid validation, and safe fallback paths.
- Versioned artifact cache with reuse, stale, invalidation, and rebuild transitions.
- Cold, warm reusable-state, degradation, quality/depth/shots sweeps, and native/TN encoding ablation.
- Raw JSON traces, CSV metrics, aggregate JSON, Markdown timing report, and eight SVG experiment plots.
- Compatible-task batching metrics, repeated-run confidence statistics, calibration data, and a version-checked
  TN-Page-to-QuantumTask adapter.

## 2. Main files

- `qute/api`: stable contracts and query models.
- `qute/quantum/backend`: backend abstraction and adapters.
- `qute/optimizer` and `qute/execution`: feasibility, costs, dispatch, execution, validation, and fallback.
- `qute/artifacts`: version-bound artifact lifecycle.
- `qute/benchmark`: workloads, runner, reporting, configuration, and plots.
- `tests/test_qute_framework.py`: contract, backend, policy, fallback, cache, and benchmark tests.

## 3. New interfaces

`QueryRequest`, `QueryResult`, `QuantumTask`, `QuantumResult`, `QualityContract`, `ResourceEstimate`,
`ExecutionPlan`, `ExecutionTrace`, `FallbackDecision`, `ArtifactMetadata`, `QuantumBackend`, and `QuteEngine`.

## 4. Verification

Run `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v` and
`python3 -m qute.benchmark.runner --config qute/benchmark/configs/smoke.json --output outputs/qute_smoke`.
The offline suite requires no cloud token or network access.

## 5. Remaining risks

- Simulator resource/time formulas are explicit research-model estimates, not calibrated hardware predictions.
- OriginQ execution still requires validation against the locally installed pyQPanda3 version and credentials.
- Classical TN approximation is a replaceable surrogate; existing TN-Page modules require a formal adapter into
  `QuantumTask` before comparative claims are made.
- PostgreSQL PGXS compilation remains unverified on this machine because PostgreSQL server headers are absent.
- SVG plots are dependency-free baseline figures; publication styling and repeated-run confidence bands remain.

See `completion_audit.md` for the requirement-by-requirement evidence and external verification boundary.

## 6. Recommended next stage

Fit calibrated cost coefficients from repeated simulator runs, run noisy-simulator sweeps, and validate
OriginQ/Wukong in an isolated credentialed environment.
