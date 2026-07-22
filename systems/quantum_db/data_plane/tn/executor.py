from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from data_plane.tn.cache import TNMultiLayerCache

_ROUTE_NAMES: tuple[str, ...] = ("tn.execute", "tn")
_TARGETS: frozenset[str] = frozenset(("page", "compute", "cache"))


def _first_text(source: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = source.get(key)
        if isinstance(value, str):
            text = value.strip()
            if text:
                return text
    return None


def _split_target_action(action: str | None) -> tuple[str | None, str]:
    if not action:
        return None, ""
    text = action.strip()
    if not text:
        return None, ""
    for sep in (".", ":", "/", "|"):
        if sep not in text:
            continue
        target, sub_action = text.split(sep, 1)
        normalized = target.strip().casefold()
        if normalized in _TARGETS:
            return normalized, sub_action.strip()
    return None, text


def _pick_payload(command: Mapping[str, Any]) -> Any:
    if "payload" in command:
        return command["payload"]
    if "params" in command:
        return command["params"]
    if "data" in command:
        return command["data"]
    return None


def _invoke_adapter(
    adapter: Any,
    action: str,
    payload: Any,
    metadata: Mapping[str, Any] | None,
) -> Any:
    if callable(adapter):
        try:
            return adapter(action, payload, metadata)
        except TypeError:
            try:
                return adapter(action, payload)
            except TypeError:
                return adapter(payload)

    method = getattr(adapter, action, None)
    if callable(method):
        try:
            return method(payload, metadata)
        except TypeError:
            try:
                return method(payload)
            except TypeError:
                return method()

    for fallback in ("execute", "run", "handle"):
        method = getattr(adapter, fallback, None)
        if not callable(method):
            continue
        try:
            return method(action, payload, metadata)
        except TypeError:
            try:
                return method(action, payload)
            except TypeError:
                try:
                    return method(payload, metadata)
                except TypeError:
                    try:
                        return method(payload)
                    except TypeError:
                        return method()

    raise TypeError(f"Unsupported TN adapter type: {type(adapter)!r}")


class _EchoAdapter:
    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    def execute(
        self,
        action: str,
        payload: Any,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "target": self.name,
            "action": action,
            "payload": payload,
        }
        if metadata:
            result["metadata"] = dict(metadata)
        return result


class TNExecutor:
    __slots__ = ("bus", "monitor", "started", "_modules")

    def __init__(
        self,
        bus: Any | None = None,
        monitor: Any | None = None,
        *,
        page: Any | None = None,
        compute: Any | None = None,
        cache: Any | None = None,
        **_: Any,
    ) -> None:
        self.bus = bus
        self.monitor = monitor
        self.started = False
        self._modules: dict[str, Any] = {
            "page": page if page is not None else _EchoAdapter("page"),
            "compute": compute if compute is not None else _EchoAdapter("compute"),
            "cache": cache if cache is not None else TNMultiLayerCache(),
        }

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

    def bind(self, target: str, module: Any) -> None:
        normalized = target.strip().casefold()
        if normalized not in _TARGETS:
            raise ValueError(f"Unsupported TN target: {target!r}")
        self._modules[normalized] = module

    def execute(
        self,
        command: Mapping[str, Any],
        metadata: Mapping[str, Any] | None = None,
    ) -> Any:
        if not isinstance(command, Mapping):
            raise TypeError("TN command must be a mapping")

        action_text = _first_text(command, "action", "op", "name", "command")
        target = _first_text(command, "target", "module", "component", "domain")
        implied_target, action = _split_target_action(action_text)
        if target is None:
            target = implied_target

        if target is None:
            raise ValueError("TN command missing target/module")
        normalized_target = target.strip().casefold()
        adapter = self._modules.get(normalized_target)
        if adapter is None:
            raise KeyError(f"Unsupported TN target: {target!r}")

        payload = _pick_payload(command)
        result = _invoke_adapter(adapter, action, payload, metadata)
        self._report_success(normalized_target)
        return result

    def _on_bus_command(
        self,
        payload: Any,
        metadata: Mapping[str, Any] | None = None,
    ) -> Any:
        if isinstance(payload, Mapping):
            return self.execute(payload, metadata=metadata)
        raise TypeError("TN bus payload must be a mapping command")

    def _report_success(self, target: str) -> None:
        monitor = self.monitor
        if monitor is None:
            return
        report_metric = getattr(monitor, "report_metric", None)
        if callable(report_metric):
            report_metric("tn_executor", "performance", f"{target}_calls", 1.0)

    __call__ = execute
