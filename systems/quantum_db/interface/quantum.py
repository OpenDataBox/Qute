"""Backend-neutral quantum execution contract."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol


class QuantumExecutorInterface(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def execute(self, command: Mapping[str, Any], metadata: Mapping[str, Any] | None = None) -> Any: ...
