from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Any


@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    evictions: int = 0


class TNCache:
    """TN 侧缓存：热点页与中间结果复用。"""

    __slots__ = ("capacity", "_store", "stats")

    def __init__(self, capacity: int = 128) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.capacity = capacity
        self._store: OrderedDict[str, Any] = OrderedDict()
        self.stats = CacheStats()

    def has(self, key: str) -> bool:
        return key in self._store

    def get(self, key: str) -> Any | None:
        if key not in self._store:
            self.stats.misses += 1
            return None
        self._store.move_to_end(key)
        self.stats.hits += 1
        return self._store[key]

    def put(self, key: str, value: Any) -> None:
        if key in self._store:
            self._store.move_to_end(key)
        self._store[key] = value
        if len(self._store) > self.capacity:
            self._store.popitem(last=False)
            self.stats.evictions += 1

    def pop(self, key: str) -> Any | None:
        return self._store.pop(key, None)

    def clear(self) -> None:
        self._store.clear()

    def snapshot(self) -> dict[str, Any]:
        total = self.stats.hits + self.stats.misses
        hit_rate = self.stats.hits / total if total else 0.0
        return {
            "capacity": self.capacity,
            "size": len(self._store),
            "hits": self.stats.hits,
            "misses": self.stats.misses,
            "evictions": self.stats.evictions,
            "hit_rate": hit_rate,
        }


# 统一缓存入口：三层缓存能力从 cache 模块导出，避免外部直接依赖 multi_cache 模块路径。
from data_plane.tn.multi_cache import (  # noqa: E402
    ArtifactEntry,
    MaterializedArtifactCache,
    QueryCanonicalCache,
    QueryCanonicalEntry,
    TNMultiLayerCache,
    TNPlanCache,
    TNPlanEntry,
)
