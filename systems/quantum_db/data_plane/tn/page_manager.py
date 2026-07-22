from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from data_plane.tn.cache import TNMultiLayerCache
from data_plane.tn.page import TNPage


@dataclass
class PageVersionInfo:
    version: int
    updated_at_ms: int


class TNPageManager:
    """管理 TN Page 的装载、写回与生命周期，不做张量计算。"""

    __slots__ = ("cache", "_storage", "_versions")

    def __init__(self, cache: TNMultiLayerCache | None = None) -> None:
        self.cache = cache if cache is not None else TNMultiLayerCache()
        self._storage: dict[str, TNPage] = {}
        self._versions: dict[str, dict[str, int]] = {}

    def _record_version(self, page_id: str) -> PageVersionInfo:
        now_ms = int(time.time() * 1000)
        current = self._versions.get(page_id)
        version = 1 if current is None else current["version"] + 1
        self._versions[page_id] = {"version": version, "updated_at_ms": now_ms}
        return PageVersionInfo(version=version, updated_at_ms=now_ms)

    def create(self, page: TNPage) -> TNPage:
        page.validate()
        version_info = self._record_version(page.page_id)
        self._storage[page.page_id] = page
        self.cache.execute(
            "artifact.put",
            {
                "artifact_type": "tn_page",
                "artifact_id": page.page_id,
                "plan_id": f"page_v{version_info.version}",
                "payload": page,
            },
        )
        return page

    def upsert(self, page: TNPage) -> TNPage:
        return self.create(page)

    def load(self, page_id: str) -> TNPage:
        cached = self.cache.execute("artifact.get", {"artifact_type": "tn_page", "artifact_id": page_id})
        if cached is not None and isinstance(getattr(cached, "payload", None), TNPage):
            return cached.payload

        page = self._storage.get(page_id)
        if page is None:
            raise KeyError(f"unknown TN page: {page_id}")
        self.cache.execute(
            "artifact.put",
            {
                "artifact_type": "tn_page",
                "artifact_id": page_id,
                "plan_id": "page_reload",
                "payload": page,
            },
        )
        return page

    def write_back(
        self,
        page_id: str,
        *,
        stats: dict[str, float] | None = None,
        tensors: list[Any] | None = None,
        artifacts: dict[str, Any] | None = None,
    ) -> TNPage:
        page = self.load(page_id)
        if stats:
            page.stats.update({k: float(v) for k, v in stats.items()})
        if tensors is not None:
            page.tensors = list(tensors)
        if artifacts:
            page.artifacts.update(artifacts)

        version_info = self._record_version(page_id)
        self.cache.execute(
            "artifact.put",
            {
                "artifact_type": "tn_page",
                "artifact_id": page_id,
                "plan_id": f"page_v{version_info.version}",
                "payload": page,
            },
        )
        return page

    def release(self, page_id: str) -> None:
        # 释放 cache（通过 tombstone 覆盖），保留存储与版本信息
        if page_id not in self._storage:
            return
        self.cache.execute(
            "artifact.put",
            {
                "artifact_type": "tn_page",
                "artifact_id": page_id,
                "plan_id": "page_released",
                "payload": None,
            },
        )

    def delete(self, page_id: str, *, expected_version: int, delete_before_ms: int) -> None:
        version_meta = self._versions.get(page_id)
        if version_meta is None:
            return
        if version_meta["version"] != expected_version:
            raise ValueError(f"version mismatch for {page_id}")
        if version_meta["updated_at_ms"] > delete_before_ms:
            raise ValueError(f"delete rejected by timestamp for {page_id}")

        self._storage.pop(page_id, None)
        self._versions.pop(page_id, None)
        self.cache.execute(
            "artifact.put",
            {
                "artifact_type": "tn_page",
                "artifact_id": page_id,
                "plan_id": "page_deleted",
                "payload": None,
            },
        )

    def version_of(self, page_id: str) -> PageVersionInfo:
        version_meta = self._versions.get(page_id)
        if version_meta is None:
            raise KeyError(f"unknown TN page version: {page_id}")
        return PageVersionInfo(
            version=int(version_meta["version"]),
            updated_at_ms=int(version_meta["updated_at_ms"]),
        )

    def list_pages(self) -> list[str]:
        return sorted(self._storage.keys())

    def describe(self, page_id: str) -> dict[str, Any]:
        page = self.load(page_id)
        version_info = self.version_of(page_id)
        data = page.summary()
        data["version"] = version_info.version
        data["updated_at_ms"] = version_info.updated_at_ms
        return data
