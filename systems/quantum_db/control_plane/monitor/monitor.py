from __future__ import annotations

from dataclasses import dataclass, field
from time import time
from typing import Any, Literal

MetricCategory = Literal["resource", "performance", "custom"]
HealthLevel = Literal["healthy", "warning", "critical", "unknown"]

_SEVERITY_RANK: dict[HealthLevel, int] = {
    "unknown": 0,
    "healthy": 1,
    "warning": 2,
    "critical": 3,
}


@dataclass(frozen=True)
class ResourceMetrics:
    cpu_percent: float | None = None
    memory_percent: float | None = None
    io_read_mb_s: float | None = None
    io_write_mb_s: float | None = None
    net_rx_mb_s: float | None = None
    net_tx_mb_s: float | None = None

    def as_dict(self) -> dict[str, float]:
        out: dict[str, float] = {}
        if self.cpu_percent is not None:
            out["cpu_percent"] = float(self.cpu_percent)
        if self.memory_percent is not None:
            out["memory_percent"] = float(self.memory_percent)
        if self.io_read_mb_s is not None:
            out["io_read_mb_s"] = float(self.io_read_mb_s)
        if self.io_write_mb_s is not None:
            out["io_write_mb_s"] = float(self.io_write_mb_s)
        if self.net_rx_mb_s is not None:
            out["net_rx_mb_s"] = float(self.net_rx_mb_s)
        if self.net_tx_mb_s is not None:
            out["net_tx_mb_s"] = float(self.net_tx_mb_s)
        return out


@dataclass(frozen=True)
class PerformanceMetrics:
    latency_ms: float | None = None
    queue_depth: float | None = None
    throughput_qps: float | None = None
    success_rate: float | None = None
    error_rate: float | None = None
    execution_ms: float | None = None
    wait_ms: float | None = None

    def as_dict(self) -> dict[str, float]:
        out: dict[str, float] = {}
        if self.latency_ms is not None:
            out["latency_ms"] = float(self.latency_ms)
        if self.queue_depth is not None:
            out["queue_depth"] = float(self.queue_depth)
        if self.throughput_qps is not None:
            out["throughput_qps"] = float(self.throughput_qps)
        if self.success_rate is not None:
            out["success_rate"] = float(self.success_rate)
        if self.error_rate is not None:
            out["error_rate"] = float(self.error_rate)
        if self.execution_ms is not None:
            out["execution_ms"] = float(self.execution_ms)
        if self.wait_ms is not None:
            out["wait_ms"] = float(self.wait_ms)
        return out


@dataclass(frozen=True)
class CustomMetrics:
    values: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, float]:
        return {name: float(value) for name, value in self.values.items()}


@dataclass(frozen=True)
class ComponentStatus:
    state: str
    updated_at: float
    detail: str = ""


@dataclass
class _MetricAggregate:
    count: int = 0
    total: float = 0.0
    min_value: float = float("inf")
    max_value: float = float("-inf")
    last_value: float = 0.0
    last_timestamp: float = 0.0

    def add(self, value: float, ts: float) -> None:
        self.count += 1
        self.total += value
        if value < self.min_value:
            self.min_value = value
        if value > self.max_value:
            self.max_value = value
        self.last_value = value
        self.last_timestamp = ts

    def snapshot(self) -> dict[str, float | int]:
        if self.count == 0:
            return {
                "count": 0,
                "avg": 0.0,
                "min": 0.0,
                "max": 0.0,
                "last": 0.0,
                "last_timestamp": 0.0,
            }
        return {
            "count": self.count,
            "avg": self.total / self.count,
            "min": self.min_value,
            "max": self.max_value,
            "last": self.last_value,
            "last_timestamp": self.last_timestamp,
        }


@dataclass(frozen=True)
class SchedulerFeedback:
    generated_at: float
    global_health: HealthLevel
    component_health: dict[str, HealthLevel]
    anomaly_summary: tuple[str, ...]


class Monitor:
    __slots__ = (
        "bus",
        "started",
        "_clock",
        "_status",
        "_metrics",
    )

    def __init__(self, bus: Any | None = None, clock: Any | None = None, **_: Any) -> None:
        self.bus = bus
        self.started = False
        self._clock = (
            clock.time if clock is not None and hasattr(clock, "time") else time
        )
        self._status: dict[str, ComponentStatus] = {}
        self._metrics: dict[
            str,
            dict[MetricCategory, dict[str, _MetricAggregate]],
        ] = {}

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False

    def ingest(
        self,
        component: str,
        *,
        status: str | None = None,
        detail: str = "",
        resource: ResourceMetrics | None = None,
        performance: PerformanceMetrics | None = None,
        custom: CustomMetrics | dict[str, float] | None = None,
        timestamp: float | None = None,
    ) -> None:
        ts = self._now(timestamp)
        if status is not None:
            self._status[component] = ComponentStatus(
                state=status,
                updated_at=ts,
                detail=detail,
            )
        if resource is not None:
            self._ingest_metric_map(component, "resource", resource.as_dict(), ts)
        if performance is not None:
            self._ingest_metric_map(component, "performance", performance.as_dict(), ts)
        if custom is not None:
            metric_map = custom.as_dict() if isinstance(custom, CustomMetrics) else custom
            self._ingest_metric_map(component, "custom", metric_map, ts)

    def report_metric(
        self,
        component: str,
        category: MetricCategory,
        name: str,
        value: float,
        *,
        timestamp: float | None = None,
    ) -> None:
        ts = self._now(timestamp)
        category_map = self._metrics.setdefault(component, {}).setdefault(category, {})
        aggregate = category_map.get(name)
        if aggregate is None:
            aggregate = _MetricAggregate()
            category_map[name] = aggregate
        aggregate.add(float(value), ts)

    def report_status(
        self,
        component: str,
        state: str,
        *,
        detail: str = "",
        timestamp: float | None = None,
    ) -> None:
        self._status[component] = ComponentStatus(
            state=state,
            updated_at=self._now(timestamp),
            detail=detail,
        )

    def snapshot(self) -> dict[str, Any]:
        generated_at = self._now(None)
        global_health, component_health, anomalies = self._evaluate_health()

        metrics_snapshot: dict[str, dict[str, dict[str, dict[str, float | int]]]] = {}
        for component, by_category in self._metrics.items():
            component_out: dict[str, dict[str, dict[str, float | int]]] = {}
            for category, metric_map in by_category.items():
                component_out[category] = {
                    metric_name: aggregate.snapshot()
                    for metric_name, aggregate in metric_map.items()
                }
            metrics_snapshot[component] = component_out

        return {
            "generated_at": generated_at,
            "global_health": global_health,
            "component_health": component_health,
            "anomaly_summary": list(anomalies),
            "status": {
                component: {
                    "state": status.state,
                    "updated_at": status.updated_at,
                    "detail": status.detail,
                }
                for component, status in self._status.items()
            },
            "metrics": metrics_snapshot,
        }

    def feedback_for_scheduler(self) -> SchedulerFeedback:
        global_health, component_health, anomalies = self._evaluate_health()
        return SchedulerFeedback(
            generated_at=self._now(None),
            global_health=global_health,
            component_health=component_health,
            anomaly_summary=anomalies,
        )

    def _ingest_metric_map(
        self,
        component: str,
        category: MetricCategory,
        metrics: dict[str, float],
        ts: float,
    ) -> None:
        category_map = self._metrics.setdefault(component, {}).setdefault(category, {})
        for metric_name, metric_value in metrics.items():
            aggregate = category_map.get(metric_name)
            if aggregate is None:
                aggregate = _MetricAggregate()
                category_map[metric_name] = aggregate
            aggregate.add(float(metric_value), ts)

    def _evaluate_health(
        self,
    ) -> tuple[HealthLevel, dict[str, HealthLevel], tuple[str, ...]]:
        components = set(self._metrics) | set(self._status)
        if not components:
            return "unknown", {}, ()

        component_health: dict[str, HealthLevel] = {}
        anomalies: list[str] = []

        for component in components:
            level: HealthLevel = "healthy"
            status = self._status.get(component)
            if status is not None:
                state = status.state.lower()
                if state in {"failed", "down", "stopped", "unavailable"}:
                    level = "critical"
                    anomalies.append(f"{component}: state={state}")
                elif state in {"degraded", "warning", "slow"}:
                    level = "warning"
                    anomalies.append(f"{component}: state={state}")

            by_category = self._metrics.get(component, {})
            for metric_map in by_category.values():
                for metric_name, aggregate in metric_map.items():
                    metric_level = self._metric_level(metric_name, aggregate.last_value)
                    if metric_level is None:
                        continue
                    if _SEVERITY_RANK[metric_level] > _SEVERITY_RANK[level]:
                        level = metric_level
                    if metric_level != "healthy":
                        anomalies.append(
                            f"{component}: {metric_name}={aggregate.last_value:.4f} ({metric_level})"
                        )

            component_health[component] = level

        global_health: HealthLevel = "healthy"
        for level in component_health.values():
            if _SEVERITY_RANK[level] > _SEVERITY_RANK[global_health]:
                global_health = level

        return global_health, component_health, tuple(anomalies)

    @staticmethod
    def _metric_level(metric_name: str, value: float) -> HealthLevel | None:
        if metric_name == "cpu_percent":
            if value >= 90.0:
                return "critical"
            if value >= 75.0:
                return "warning"
            return "healthy"
        if metric_name == "memory_percent":
            if value >= 90.0:
                return "critical"
            if value >= 80.0:
                return "warning"
            return "healthy"
        if metric_name in {"latency_ms", "execution_ms"}:
            if value >= 1000.0:
                return "critical"
            if value >= 500.0:
                return "warning"
            return "healthy"
        if metric_name == "wait_ms":
            if value >= 2000.0:
                return "critical"
            if value >= 800.0:
                return "warning"
            return "healthy"
        if metric_name == "queue_depth":
            if value >= 1000.0:
                return "critical"
            if value >= 300.0:
                return "warning"
            return "healthy"
        if metric_name == "error_rate":
            if value >= 0.10:
                return "critical"
            if value >= 0.03:
                return "warning"
            return "healthy"
        if metric_name == "success_rate":
            if value <= 0.90:
                return "critical"
            if value <= 0.97:
                return "warning"
            return "healthy"
        return None

    def _now(self, ts: float | None) -> float:
        if ts is not None:
            return float(ts)
        return float(self._clock())
