# Qute first-round architecture

The classical dataset is authoritative. A `QueryRequest` becomes a logical plan and four candidate policies:
C0 classical exact, C1 manual hybrid, C2 static quantum-if-feasible, and C3 adaptive minimum estimated cost
under quality/resource constraints. Every policy returns one `QueryResult` and one `ExecutionTrace`.

C3 supports five explicit strategies: `quantum-first`, `classical-first`, `min-estimated-latency`,
`min-cost-under-quality-constraint`, and `fallback-safe`. Every strategy applies feasibility guards; a quantum
preference never bypasses qubit, depth, shots, latency, or quality constraints.

Quantum operators (`QEXPECT`, `QMEASURE`, `QSIMILARITY`, `QESTIMATE`) are submitted only through the
`QuantumBackend` interface. Ideal, noisy, and optional OriginQ implementations share the same task/result
types. Quantum estimates are validated against the quality contract; they are never labeled as exact SQL
results. Failed or rejected plans produce a structured `FallbackDecision` and execute the classical oracle.

Artifacts are versioned by authoritative data source/version, encoding, circuit, observable, backend, noise
model, transpilation settings, and shots. A data-version change makes older artifacts for that source stale
without invalidating unrelated datasets. Benchmark runs persist configuration, software
and backend metadata, raw JSON traces, aggregate CSV, and an end-to-end timing report.

Compatible tasks are grouped by state reference/probabilities, circuit skeleton, backend, and shots while
allowing different observables. Batch outputs record wait time, execution time, and amortized preparation and
compile time. `TNPageTaskAdapter` is the only supported bridge from a versioned TN-Page through `TNExporter`
into `QuantumTask`; mismatched data versions are rejected before backend execution.

The PostgreSQL extension and sidecar remain optional ingress layers. They must translate into this core model;
they are not the source of SQL truth or benchmark semantics.
