from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

from data_plane.quantum.backend import BackendConfig

from .protocol import MAX_REQUEST_BYTES, PROTOCOL_VERSION, QDBError, RpcRequest
from .service import QuantumDatabaseService


class UnixRpcServer:
    def __init__(self, socket_path: str, service: QuantumDatabaseService) -> None:
        self.socket_path = socket_path
        self.service = service

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request_id = ""
        try:
            raw = await reader.readline()
            if not raw or len(raw) > MAX_REQUEST_BYTES:
                raise QDBError("REQUEST_TOO_LARGE", "request exceeds size limit")
            request = RpcRequest.parse(json.loads(raw))
            request_id = request.request_id
            result = await asyncio.to_thread(self.service.dispatch, request.method, request.params)
            response: dict[str, Any] = {"version": PROTOCOL_VERSION, "id": request_id, "result": result}
        except QDBError as exc:
            response = {"version": PROTOCOL_VERSION, "id": request_id, "error": exc.as_rpc_error()}
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            response = {"version": PROTOCOL_VERSION, "id": request_id, "error": {"code": "INVALID_JSON", "message": str(exc), "retryable": False}}
        except Exception as exc:
            response = {"version": PROTOCOL_VERSION, "id": request_id, "error": {"code": "INTERNAL_ERROR", "message": f"{type(exc).__name__}: {exc}", "retryable": False}}
        encoded = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
        if len(encoded) > MAX_REQUEST_BYTES:
            encoded = json.dumps({
                "version": PROTOCOL_VERSION, "id": request_id,
                "error": {"code": "RESPONSE_TOO_LARGE", "message": "response exceeds size limit", "retryable": True},
            }, separators=(",", ":")).encode() + b"\n"
        writer.write(encoded)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def run(self) -> None:
        path = Path(self.socket_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        server = await asyncio.start_unix_server(self.handle, path=self.socket_path, limit=MAX_REQUEST_BYTES + 1)
        os.chmod(self.socket_path, 0o600)
        async with server:
            await server.serve_forever()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Quantum DB local sidecar")
    parser.add_argument("--socket", default=os.getenv("QDB_SOCKET", "/tmp/qdb.sock"))
    parser.add_argument("--state", default=os.getenv("QDB_STATE", "outputs/qdb_jobs.sqlite3"))
    parser.add_argument("--backend", default=os.getenv("QDB_BACKEND", "qpanda3-sim"))
    parser.add_argument("--qubits", type=int, default=int(os.getenv("QDB_QUBITS", "180")))
    args = parser.parse_args(argv)
    token = os.getenv("ORIGINQC_API_KEY", "")
    backend = BackendConfig(backend_name=args.backend, qcloud_backend_name=os.getenv("QDB_QCLOUD_BACKEND", "WK_C180"), api_token=token, num_qubits=args.qubits, allow_local_fallback=not bool(token))
    service = QuantumDatabaseService(state_path=args.state, backend_config=backend)
    try:
        asyncio.run(UnixRpcServer(args.socket, service).run())
    except KeyboardInterrupt:
        return 0
    finally:
        service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
