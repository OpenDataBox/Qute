from __future__ import annotations

from dataclasses import asdict, dataclass

from .relational_ir import RelationalIR


@dataclass(frozen=True, slots=True)
class RouteDecision:
    backend: str
    reason: str
    fallback_backend: str = "classical"
    requires_recheck: bool = True

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


class QueryRouter:
    def __init__(self, *, max_qubits: int = 180, max_depth: int = 500, quantum_selectivity: float = 0.15, tn_selectivity: float = 0.45) -> None:
        self.max_qubits = max_qubits
        self.max_depth = max_depth
        self.quantum_selectivity = quantum_selectivity
        self.tn_selectivity = tn_selectivity

    def decide(self, ir: RelationalIR, *, qubits: int = 0, depth: int = 0, queue_depth: int = 0) -> RouteDecision:
        hint = ir.hint
        if hint == "classical":
            return RouteDecision("classical", "forced by QDB_CLASSICAL")
        if qubits > self.max_qubits:
            return RouteDecision("classical", "qubit requirement exceeds backend capacity")
        if depth > self.max_depth:
            return RouteDecision("classical", "circuit depth exceeds backend limit")
        if queue_depth > 32 and hint not in {"quantum"}:
            return RouteDecision("tn", "quantum queue is congested")
        if hint == "quantum":
            return RouteDecision("quantum", "forced by QDB_QUANTUM")
        if hint == "tn":
            return RouteDecision("tn", "forced by QDB_TN")
        if hint == "hybrid":
            return RouteDecision("hybrid", "forced by QDB_HYBRID")
        selectivity = ir.estimated_selectivity
        if selectivity is None or not ir.predicates:
            return RouteDecision("classical", "missing selective predicate or statistics")
        if selectivity <= self.quantum_selectivity:
            return RouteDecision("quantum", "low-selectivity equality candidate")
        if selectivity <= self.tn_selectivity and len(ir.predicates) > 1:
            return RouteDecision("hybrid", "multi-attribute selective predicate")
        if selectivity <= self.tn_selectivity:
            return RouteDecision("tn", "TN selectivity estimation is cost effective")
        return RouteDecision("classical", "classical scan has lower expected cost")
