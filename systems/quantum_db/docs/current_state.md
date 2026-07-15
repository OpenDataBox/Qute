# Qute current-state audit

## Existing assets

- `Qute-main` contains a real-device low-selectivity Grover experiment, bit-order probing, `U3 + CZ`
  circuit construction, QCloud polling, CSV datasets, and merged JSON reporting. It is an experiment pipeline,
  not a general query engine.
- `storage/data_plane/quantum` contains a pyQPanda3/QCloud adapter, circuit IR validation, local fallback,
  and Wukong topology configuration. SDK availability is optional.
- `storage/data_plane/tn` contains TN page construction, contraction, caching, workload metrics, and export to
  quantum IR. Existing experiment scripts already produce several hardware/resource reports.
- `storage/control_plane` contains a scheduler, bus, semantic parser, and basic IR builder. Several public
  interfaces were placeholders; routing had no quality/resource contract.
- `storage/qdb` and `storage/pg_extension` provide a local JSON-RPC sidecar and an initial PostgreSQL
  integration. PostgreSQL remains authoritative and registered datasets are read-only.

## Current query and backend boundaries

- Query inputs are currently split between free-form semantic requests, ad-hoc dictionaries, experiment CLI
  arguments, and PostgreSQL SQL text.
- Quantum execution is represented by gate-operation dictionaries accepted by `QuantumExecutor`.
- Supported hardware integration is pyQPanda3 QCloud when installed and configured; otherwise the legacy
  adapter can simulate counts locally.
- Existing state preparation is TN export or the specialized Grover builder. Neither provides a stable
  operator-level `QuantumTask` contract.

## Reusable versus replaceable code

Reusable: quantum response validation, hardware profiles, TN workload service/exporter, scheduler primitives,
QCloud security checks, Qute datasets, and experiment result artifacts.

To replace or isolate: TODO-only protocol interfaces, implicit local random fallback presented as a backend,
experiment-specific task dictionaries, duplicated `storage-main 2`, and metrics that omit planning,
validation, queue, or fallback time.

## Missing before this delivery

- Stable request/result/quality/resource/trace models.
- A backend-neutral ideal and noisy simulator.
- Configurable C0/C1/C2/C3 execution policies.
- Explicit feasibility and fallback decisions.
- Version-bound quantum artifact lifecycle.
- Reproducible cold, warm, and failure workloads with raw end-to-end traces.

`storage-main 2` is retained as historical data but is not an implementation source.
