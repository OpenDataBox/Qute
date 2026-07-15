from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from data_plane.quantum.adapter import Qpanda3Adapter
from data_plane.quantum.backend import BackendConfig

_ROUTE_NAMES: tuple[str, ...] = ("quantum.execute", "quantum")


class QuantumExecutor:
    __slots__ = ("bus", "monitor", "started", "adapter")

    def __init__(self, bus: Any | None = None, monitor: Any | None = None, backend_config: BackendConfig | None = None, **_: Any) -> None:
        self.bus = bus
        self.monitor = monitor
        self.started = False
        self.adapter = Qpanda3Adapter(config=backend_config)

    def start(self) -> None:
        self.started = True
        register = getattr(self.bus, "register", None)
        if callable(register):
            for name in _ROUTE_NAMES:
                register(name, self._on_bus_command, lane="command")

    def stop(self) -> None:
        unregister = getattr(self.bus, "unregister", None)
        if callable(unregister):
            for name in _ROUTE_NAMES:
                unregister(name, lane="command")
        self.started = False

    def execute(self, command: Mapping[str, Any], metadata: Mapping[str, Any] | None = None) -> Any:
        if not isinstance(command, Mapping):
            raise TypeError("Quantum command must be a mapping")
        action = str(command.get("action", "")).strip().lower()
        payload = command.get("payload", command.get("params", {}))
        if not isinstance(payload, dict):
            payload = {}

        trace_id = ""
        if isinstance(metadata, Mapping):
            trace_id = str(metadata.get("trace_id", metadata.get("request_id", "")))

        if action == "preflight":
            result = self.adapter.preflight(dict(payload.get("ir", {})), trace_id=trace_id or None)
            return {"status": "ok", "action": action, "execution_mode": "cloud_or_local_policy", "result": result}
        if action == "compile":
            result = self.adapter.compile(dict(payload.get("ir", {})), trace_id=trace_id or None)
            return {"status": "ok", "action": action, "execution_mode": result.metadata.get("execution_mode", "unknown"), "result": result}
        if action == "estimate":
            result = self.adapter.estimate(dict(payload.get("ir", {})), trace_id=trace_id or None)
            return {"status": "ok", "action": action, "execution_mode": result.get("execution_mode", "cloud"), "result": result}
        if action == "run":
            compiled = payload.get("compiled")
            if compiled is None:
                compiled = self.adapter.compile(dict(payload.get("ir", {})), trace_id=trace_id or None)
            shots = int(payload.get("shots", 1024))
            result = self.adapter.run(compiled, shots=shots, trace_id=trace_id or None,
                                      wait_for_result=bool(payload.get("wait_for_result", False)))
            return {"status": "ok", "action": action, "execution_mode": result.metadata.get("execution_mode", "unknown"), "result": result}
        raise ValueError(f"unsupported quantum action: {action}")

    def _on_bus_command(self, payload: Any, metadata: Mapping[str, Any] | None = None) -> Any:
        if isinstance(payload, Mapping):
            return self.execute(payload, metadata)
        raise TypeError("Quantum bus payload must be a mapping command")

    __call__ = execute
