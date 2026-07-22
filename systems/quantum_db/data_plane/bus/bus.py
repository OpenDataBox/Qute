from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

PayloadHandler = Callable[[Any, Mapping[str, Any] | None], Any]


class Bus:
    __slots__ = ("started", "_routes", "_subscribers", "_next_subscription_id")

    def __init__(self) -> None:
        self.started = False
        self._routes: dict[str, PayloadHandler] = {}
        self._subscribers: dict[str, dict[int, PayloadHandler]] = {}
        self._next_subscription_id = 1

    @staticmethod
    def _key(lane: str, name: str) -> str:
        return f"{lane}:{name}"

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False
        self._routes.clear()
        self._subscribers.clear()
        self._next_subscription_id = 1

    def register(self, name: str, handler: PayloadHandler, *, lane: str = "command") -> None:
        self._routes[self._key(lane, name)] = handler

    def unregister(self, name: str, *, lane: str = "command") -> None:
        self._routes.pop(self._key(lane, name), None)

    def send(
        self,
        name: str,
        payload: Any,
        *,
        lane: str = "command",
        metadata: Mapping[str, Any] | None = None,
    ) -> Any:
        handler = self._routes.get(self._key(lane, name))
        if handler is None:
            raise KeyError(f"No route registered for {lane}:{name}")
        return handler(payload, metadata)

    def subscribe(
        self,
        topic: str,
        handler: PayloadHandler,
        *,
        lane: str = "data",
    ) -> int:
        key = self._key(lane, topic)
        sid = self._next_subscription_id
        self._next_subscription_id = sid + 1
        bucket = self._subscribers.get(key)
        if bucket is None:
            self._subscribers[key] = {sid: handler}
        else:
            bucket[sid] = handler
        return sid

    def unsubscribe(self, topic: str, subscription_id: int, *, lane: str = "data") -> bool:
        key = self._key(lane, topic)
        bucket = self._subscribers.get(key)
        if not bucket:
            return False
        removed = bucket.pop(subscription_id, None) is not None
        if not bucket:
            self._subscribers.pop(key, None)
        return removed

    def publish(
        self,
        topic: str,
        payload: Any,
        *,
        lane: str = "data",
        metadata: Mapping[str, Any] | None = None,
    ) -> int:
        bucket = self._subscribers.get(self._key(lane, topic))
        if not bucket:
            return 0
        for handler in bucket.values():
            handler(payload, metadata)
        return len(bucket)