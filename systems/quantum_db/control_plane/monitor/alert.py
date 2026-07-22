"""Stateless threshold alerts over a Monitor snapshot."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

Comparison = Literal[">=", "<="]
Severity = Literal["warning", "critical"]


@dataclass(frozen=True, slots=True)
class AlertRule:
    metric: str
    threshold: float
    comparison: Comparison = ">="
    severity: Severity = "warning"


@dataclass(frozen=True, slots=True)
class Alert:
    component: str
    metric: str
    value: float
    threshold: float
    severity: Severity


class AlertEvaluator:
    def __init__(self, rules: list[AlertRule] | tuple[AlertRule, ...] = ()) -> None:
        self.rules = tuple(rules)

    def evaluate(self, snapshot: dict[str, Any]) -> list[Alert]:
        alerts: list[Alert] = []
        metrics = snapshot.get("metrics", {})
        if not isinstance(metrics, dict):
            return alerts
        for component, categories in metrics.items():
            if not isinstance(categories, dict):
                continue
            flattened = self._flatten(categories)
            for rule in self.rules:
                value = flattened.get(rule.metric)
                if value is None:
                    continue
                matched = value >= rule.threshold if rule.comparison == ">=" else value <= rule.threshold
                if matched:
                    alerts.append(Alert(str(component), rule.metric, value, rule.threshold, rule.severity))
        return alerts

    @staticmethod
    def _flatten(categories: dict[str, Any]) -> dict[str, float]:
        values: dict[str, float] = {}
        for metric_map in categories.values():
            if not isinstance(metric_map, dict):
                continue
            for name, aggregate in metric_map.items():
                if isinstance(aggregate, dict) and isinstance(aggregate.get("last"), (int, float)):
                    values[str(name)] = float(aggregate["last"])
        return values
