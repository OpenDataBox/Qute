"""Explicit, non-executing fallback decisions for quantum adapter failures."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FallbackDecision:
    action: str
    fallback_backend: str | None
    permitted: bool
    reason: str
    retryable: bool


class QuantumFallbackPolicy:
    """Classifies failures without silently running a different backend."""

    _RETRYABLE = frozenset({"TimeoutError", "ConnectionError", "OSError", "URLError", "HTTPError"})

    def decide(self, *, action: str, error: BaseException, allow_local_fallback: bool,
               no_fallback_actions: tuple[str, ...] = ()) -> FallbackDecision:
        normalized_action = action.strip().lower() or "unknown"
        error_name = type(error).__name__
        retryable = error_name in self._RETRYABLE
        permitted = bool(allow_local_fallback and normalized_action not in set(no_fallback_actions))
        return FallbackDecision(
            action=normalized_action,
            fallback_backend="local_simulator" if permitted else None,
            permitted=permitted,
            reason=f"{error_name}: {error}",
            retryable=retryable,
        )
