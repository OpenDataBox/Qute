# Qute experiment field dictionary

| Field | Unit/type | Meaning |
|---|---|---|
| `query_id` | string | Stable workload query identifier. |
| `dataset_size` | rows | Authoritative classical input cardinality. |
| `policy` | C0–C3 | Classical oracle, manual hybrid, static, or adaptive policy. |
| `optimization_strategy` | enum | C3 quantum-first, classical-first, latency, quality-constrained cost, or fallback-safe strategy. |
| `selected_path` | enum | Final classical, TN, quantum, or hybrid path. |
| `candidate_path_costs` | JSON/ms | Explainable predicted costs considered by the dispatcher. |
| `plan_ms` | ms | Logical plan, resource estimation, cache lookup, and dispatch. |
| `prepare_ms` | ms | Encoding/state or reusable artifact preparation. |
| `compile_ms` | ms | Circuit construction/transpilation; amortized on cache reuse. |
| `submit_ms` | ms | Backend submission overhead. |
| `queue_ms` | ms | Backend queue delay. |
| `execute_ms` | ms | Classical, simulator, or device execution. |
| `measure_ms` | ms | Shot acquisition and measurement decoding. |
| `postprocess_ms` | ms | Classical reconstruction/aggregation. |
| `validation_ms` | ms | Quality-contract and oracle comparison. |
| `fallback_ms` | ms | Extra cost after rejecting or failing the selected path. |
| `e2e_ms` | ms | Sum of all timing components above. |
| `error_or_confidence` | ratio | Relative observed/estimated error; trace also stores confidence interval and level. |
| `shots` | count | Measurements requested from the quantum backend. |
| `logical_qubits` | count | Logical state/circuit qubits. |
| `physical_qubits` | count | Estimated backend qubits after overhead. |
| `depth` | layers | Estimated circuit depth. |
| `two_qubit_gate_count` | count | Estimated entangling gate count. |
| `cache_hit` | boolean | Whether the exact versioned artifact key was reused. |
| `fallback_triggered` | boolean | Whether the intended quantum/hybrid path was replaced by the oracle. |
| `fallback_reason` | string | Structured, human-readable rejection/failure reason. |
| `fallback_rate` | ratio | Per-run fallback indicator; aggregate reports average it over a workload. |
| `cache_reuse_rate` | ratio | Per-run cache-hit indicator; aggregate reports average it over a workload. |
| `estimated_fidelity` | ratio | Backend/encoding fidelity estimate when available. |
| `reconstruction_error` | ratio | Relative L1 error introduced by the encoding artifact. |
| `query_error` | ratio | Observed query-result error against the C0 oracle. |

Raw traces additionally retain quality/resource contracts, backend and noise metadata, artifact/version keys,
structured errors, final result type, and exactness. Reported speed claims must use `e2e_ms`; individual timing
components are diagnostic only.

`batch_metrics.json` records `batch_size`, `batch_wait_time_ms`, `batch_execution_time_ms`,
`amortized_compile_time_ms`, and `amortized_prepare_time_ms`. `summary.json` reports repeated-run means,
standard deviations, and 95% confidence half-widths. `calibration.json` preserves estimated versus observed
end-to-end latency for subsequent cost-model calibration.
