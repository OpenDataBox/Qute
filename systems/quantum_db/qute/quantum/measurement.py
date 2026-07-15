from __future__ import annotations

import math
import random
from typing import Any


def normalize_probabilities(raw: dict[str, Any]) -> dict[str, float]:
    values = {str(key): max(0.0, float(value)) for key, value in raw.items()}
    total = sum(values.values())
    if total <= 0:
        raise ValueError("probability distribution has no positive mass")
    return {key: value / total for key, value in values.items()}


def sample_histogram(probabilities: dict[str, float], shots: int, seed: int) -> dict[str, int]:
    rng, states, weights = random.Random(seed), list(probabilities), list(probabilities.values())
    histogram = {state: 0 for state in states}
    for state in rng.choices(states, weights=weights, k=shots):
        histogram[state] += 1
    return {key: value for key, value in histogram.items() if value}


def mean_and_interval(samples: list[float], confidence: float = 0.95) -> tuple[float, float, tuple[float, float]]:
    if not samples:
        return 0.0, 0.0, (0.0, 0.0)
    mean = sum(samples) / len(samples)
    variance = sum((value - mean) ** 2 for value in samples) / max(1, len(samples) - 1)
    z = 1.96 if confidence >= 0.95 else 1.645
    margin = z * math.sqrt(variance / len(samples))
    return mean, variance, (mean - margin, mean + margin)
