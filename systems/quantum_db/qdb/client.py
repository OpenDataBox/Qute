from __future__ import annotations

import json
import socket
import uuid
from typing import Any

from .protocol import MAX_REQUEST_BYTES, PROTOCOL_VERSION, QDBError


def call(socket_path: str, method: str, params: dict[str, Any], *, timeout: float = 30.0) -> Any:
    request_id = str(uuid.uuid4())
    payload = json.dumps({"version": PROTOCOL_VERSION, "id": request_id, "method": method, "params": params}, separators=(",", ":")).encode() + b"\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(socket_path)
        conn.sendall(payload)
        file = conn.makefile("rb")
        raw_response = file.readline(MAX_REQUEST_BYTES + 1)
        if not raw_response or len(raw_response) > MAX_REQUEST_BYTES:
            raise QDBError("RESPONSE_TOO_LARGE", "sidecar response exceeds size limit", retryable=True)
        response = json.loads(raw_response)
    if response.get("id") != request_id:
        raise QDBError("INVALID_RESPONSE", "response id mismatch")
    if "error" in response:
        error = response["error"]
        raise QDBError(str(error.get("code", "RPC_ERROR")), str(error.get("message", "sidecar error")), retryable=bool(error.get("retryable")))
    return response.get("result")
