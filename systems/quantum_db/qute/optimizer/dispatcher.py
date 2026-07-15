from __future__ import annotations

from qute.api.contracts import ExecutionPlan, ResourceEstimate
from qute.api.query_request import ExecutionPolicy, OptimizationStrategy, QueryRequest

from .cost_model import candidate_costs
from .feasibility import check_feasibility


class Dispatcher:
    def choose(self, request: QueryRequest, *, plan_id: str, estimate: ResourceEstimate, cache_hit: bool) -> ExecutionPlan:
        costs = candidate_costs(request, estimate, cache_hit=cache_hit)
        feasible, reasons = check_feasibility(estimate, request)
        if request.force_backend:
            requested = request.force_backend.lower()
            aliases = {"classical": "classical_exact", "tn": "classical_tn", "quantum": "quantum", "hybrid": "hybrid"}
            if requested not in aliases:
                raise ValueError(f"unsupported forced backend: {request.force_backend}")
            path, reason = aliases[requested], f"forced backend: {requested}"
            if path in {"quantum", "hybrid"} and not feasible:
                path, reason = "classical_exact", "forced quantum backend infeasible: " + "; ".join(reasons)
        elif request.policy == ExecutionPolicy.C0_CLASSICAL:
            path, reason = "classical_exact", "C0 classical oracle"
        elif request.policy == ExecutionPolicy.C1_MANUAL_HYBRID:
            path, reason = "hybrid", "C1 manual hybrid request"
        elif request.policy == ExecutionPolicy.C2_STATIC:
            path, reason = ("quantum", "C2 quantum feasible") if feasible else ("classical_exact", "C2 feasibility fallback: " + "; ".join(reasons))
        else:
            allowed = {"classical_exact": costs["classical_exact"], "classical_tn": costs["classical_tn"]}
            if feasible:
                allowed.update({"quantum": costs["quantum"], "hybrid": costs["hybrid"]})
            strategy = request.optimization_strategy
            if strategy == OptimizationStrategy.QUANTUM_FIRST:
                path = "quantum" if feasible else min(allowed, key=allowed.get)
                reason = "C3 quantum-first with feasibility guard"
            elif strategy == OptimizationStrategy.CLASSICAL_FIRST:
                path = "classical_exact"
                reason = "C3 classical-first"
            elif strategy == OptimizationStrategy.FALLBACK_SAFE:
                path = "hybrid" if feasible else "classical_exact"
                reason = "C3 fallback-safe chooses validated hybrid or exact classical"
            elif strategy == OptimizationStrategy.MIN_ESTIMATED_LATENCY:
                path = min(allowed, key=allowed.get)
                reason = "C3 minimum estimated end-to-end latency"
            else:
                quality_safe = {name: cost for name, cost in allowed.items() if name not in {"quantum", "hybrid"} or feasible}
                path = min(quality_safe, key=quality_safe.get)
                reason = "C3 minimum cost under quality/resource constraints"
            if not feasible:
                reason += ": " + "; ".join(reasons)
        return ExecutionPlan(plan_id, request.policy.value, path, costs, estimate, reason)
