from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ErrorCode:
    code: str
    retryable: bool = False


INVALID_REQUEST = ErrorCode("INVALID_REQUEST")
SIDECAR_UNAVAILABLE = ErrorCode("SIDECAR_UNAVAILABLE", True)
PREFLIGHT_FAILED = ErrorCode("PREFLIGHT_FAILED")
BACKEND_TIMEOUT = ErrorCode("BACKEND_TIMEOUT", True)
EXECUTION_FAILED = ErrorCode("EXECUTION_FAILED", True)
SNAPSHOT_MISMATCH = ErrorCode("SNAPSHOT_MISMATCH")
