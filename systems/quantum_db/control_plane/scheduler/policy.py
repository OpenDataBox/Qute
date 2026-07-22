"""Pure scheduling advice derived from monitor feedback."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class SchedulingAdvice:
    max_dispatch: int
    priority_delta: int
    prefer_classical_fallback: bool
    reason: str


class AdaptiveSchedulingPolicy:
    """Maps health feedback to advice; it never operates queues or executors."""

    def advise(self, feedback: Any, *, requested_dispatch: int = 1) -> SchedulingAdvice:
        requested = max(1, int(requested_dispatch))
        health = str(getattr(feedback, "global_health", "unknown")).lower()
        anomalies = tuple(getattr(feedback, "anomaly_summary", ()) or ())
        if health == "critical":
            return SchedulingAdvice(1, -10, True, "critical monitor health")
        if health == "warning":
            return SchedulingAdvice(max(1, requested // 2), -2, True, "warning monitor health")
        if health == "healthy":
            return SchedulingAdvice(requested, 0, False, "healthy monitor state")
        return SchedulingAdvice(1, -1, True, "unknown monitor health" if not anomalies else "; ".join(map(str, anomalies)))
