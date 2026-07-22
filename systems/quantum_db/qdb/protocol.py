from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

PROTOCOL_VERSION = "1.0"
MAX_REQUEST_BYTES = 1_048_576


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


TERMINAL_STATUSES = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMED_OUT}


class QDBError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.data = data or {}

    def as_rpc_error(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "retryable": self.retryable, "data": self.data}


@dataclass(frozen=True, slots=True)
class RpcRequest:
    request_id: str
    method: str
    params: dict[str, Any]
    version: str = PROTOCOL_VERSION

    @classmethod
    def parse(cls, value: Any) -> "RpcRequest":
        if not isinstance(value, dict):
            raise QDBError("INVALID_REQUEST", "request must be a JSON object")
        version = str(value.get("version", ""))
        if version != PROTOCOL_VERSION:
            raise QDBError("UNSUPPORTED_VERSION", f"unsupported protocol version: {version!r}")
        method = str(value.get("method", "")).strip()
        params = value.get("params", {})
        if not method or not isinstance(params, dict):
            raise QDBError("INVALID_REQUEST", "method and object params are required")
        return cls(str(value.get("id", "")), method, params, version)
