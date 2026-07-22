"""Data/event/status-lane facade over the in-process transport."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .bus import Bus, PayloadHandler


class DataBus:
    __slots__ = ("_bus", "_lane")

    def __init__(self, bus: Bus | None = None, *, lane: str = "data") -> None:
        if lane not in {"data", "event", "status"}:
            raise ValueError("DataBus lane must be data, event, or status")
        self._bus = bus or Bus()
        self._lane = lane

    def start(self) -> None:
        self._bus.start()

    def stop(self) -> None:
        self._bus.stop()

    def subscribe(self, topic: str, handler: PayloadHandler) -> int:
        return self._bus.subscribe(topic, handler, lane=self._lane)

    def unsubscribe(self, topic: str, subscription_id: int) -> bool:
        return self._bus.unsubscribe(topic, subscription_id, lane=self._lane)

    def publish(self, topic: str, payload: Any, *, metadata: Mapping[str, Any] | None = None) -> int:
        return self._bus.publish(topic, payload, lane=self._lane, metadata=metadata)
