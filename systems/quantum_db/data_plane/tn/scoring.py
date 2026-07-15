from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScoreWeights:
    query_utility: float = 0.25
    approximation_error: float = 0.2
    reconstruction_cost: float = 0.15
    fidelity_loss: float = 0.2
    materialization_latency: float = 0.2

    def normalized(self) -> "ScoreWeights":
        total = (
            self.query_utility
            + self.approximation_error
            + self.reconstruction_cost
            + self.fidelity_loss
            + self.materialization_latency
        )
        if total <= 0:
            raise ValueError("score weight total must be positive")
        return ScoreWeights(
            query_utility=self.query_utility / total,
            approximation_error=self.approximation_error / total,
            reconstruction_cost=self.reconstruction_cost / total,
            fidelity_loss=self.fidelity_loss / total,
            materialization_latency=self.materialization_latency / total,
        )


@dataclass(frozen=True)
class MetricBounds:
    low: float
    high: float

    def normalize(self, value: float) -> float:
        if self.high <= self.low:
            return 0.0
        scaled = (value - self.low) / (self.high - self.low)
        if scaled < 0.0:
            return 0.0
        if scaled > 1.0:
            return 1.0
        return scaled


DEFAULT_BOUNDS: dict[str, MetricBounds] = {
    "query_utility": MetricBounds(0.0, 1.0),
    "approximation_error": MetricBounds(0.0, 1.0),
    "reconstruction_cost": MetricBounds(0.0, 1.0),
    "fidelity_loss": MetricBounds(0.0, 1.0),
    "materialization_latency": MetricBounds(0.0, 1.0),
}


def unified_score(
    *,
    query_utility: float,
    approximation_error: float,
    reconstruction_cost: float,
    fidelity_loss: float,
    materialization_latency: float,
    weights: ScoreWeights | None = None,
    bounds: dict[str, MetricBounds] | None = None,
) -> tuple[float, dict[str, float]]:
    """统一多标准打分（utility 最大化，其余成本最小化）。"""

    normalized_weights = (weights or ScoreWeights()).normalized()
    metric_bounds = DEFAULT_BOUNDS if bounds is None else bounds

    u = metric_bounds["query_utility"].normalize(query_utility)
    e = metric_bounds["approximation_error"].normalize(approximation_error)
    r = metric_bounds["reconstruction_cost"].normalize(reconstruction_cost)
    f = metric_bounds["fidelity_loss"].normalize(fidelity_loss)
    t = metric_bounds["materialization_latency"].normalize(materialization_latency)

    score = (
        normalized_weights.query_utility * u
        - normalized_weights.approximation_error * e
        - normalized_weights.reconstruction_cost * r
        - normalized_weights.fidelity_loss * f
        - normalized_weights.materialization_latency * t
    )
    breakdown = {
        "query_utility_norm": u,
        "approximation_error_norm": e,
        "reconstruction_cost_norm": r,
        "fidelity_loss_norm": f,
        "materialization_latency_norm": t,
    }
    return score, breakdown
