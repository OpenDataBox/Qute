"""Low-latency command-lane facade over the in-process transport."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .bus import Bus, PayloadHandler


class CommandBus:
    __slots__ = ("_bus",)

    def __init__(self, bus: Bus | None = None) -> None:
        self._bus = bus or Bus()

    def start(self) -> None:
        self._bus.start()

    def stop(self) -> None:
        self._bus.stop()

    def register(self, name: str, handler: PayloadHandler) -> None:
        self._bus.register(name, handler, lane="command")

    def unregister(self, name: str) -> None:
        self._bus.unregister(name, lane="command")

    def send(self, name: str, payload: Any, *, metadata: Mapping[str, Any] | None = None) -> Any:
        return self._bus.send(name, payload, lane="command", metadata=metadata)
