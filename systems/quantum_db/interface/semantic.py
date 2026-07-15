"""Semantic layer boundary used by SQL/intent callers."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol


class SemanticInterface(Protocol):
    def parse(self, source: str) -> Any: ...
    def build_ir(self, request: Mapping[str, Any]) -> Any: ...
    def explain(self, request: Mapping[str, Any]) -> Mapping[str, Any]: ...
