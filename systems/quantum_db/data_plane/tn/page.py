from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class TNPageMetadata:
    """TN Page 元数据。"""

    page_id: str
    version: str = "v1"
    layout: str = "mps"
    physical_dims: tuple[int, ...] = ()
    bond_dims: tuple[int, ...] = ()
    encoding: str = "fft_topk"
    graph_data_ref: str | None = None
    graph_hardware_ref: str | None = None
    mapping_ref: str | None = None
    tags: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class TNPage:
    """TN page 数据结构：只承载内容与元信息，不负责 IO。"""

    metadata: TNPageMetadata
    tensors: list[Any] = field(default_factory=list)
    stats: dict[str, float] = field(default_factory=dict)
    artifacts: dict[str, Any] = field(default_factory=dict)

    @property
    def page_id(self) -> str:
        return self.metadata.page_id

    def validate(self) -> None:
        if not self.metadata.page_id.strip():
            raise ValueError("page_id must not be empty")
        if self.metadata.layout not in {"mps", "tt", "tree"}:
            raise ValueError(f"unsupported layout: {self.metadata.layout}")
        if self.metadata.physical_dims and any(dim <= 0 for dim in self.metadata.physical_dims):
            raise ValueError("physical_dims must be positive")
        if self.metadata.bond_dims and any(dim <= 0 for dim in self.metadata.bond_dims):
            raise ValueError("bond_dims must be positive")
        if self.metadata.bond_dims and self.metadata.layout == "mps":
            expected = max(len(self.metadata.physical_dims) - 1, 0)
            if len(self.metadata.bond_dims) not in {0, expected}:
                raise ValueError("for MPS, bond_dims length should be len(physical_dims)-1")

    def update_stats(self, **metrics: float) -> None:
        for key, value in metrics.items():
            self.stats[key] = float(value)

    def summary(self) -> dict[str, Any]:
        return {
            "page_id": self.metadata.page_id,
            "version": self.metadata.version,
            "layout": self.metadata.layout,
            "num_tensors": len(self.tensors),
            "physical_dims": self.metadata.physical_dims,
            "bond_dims": self.metadata.bond_dims,
            "encoding": self.metadata.encoding,
            "stats": dict(self.stats),
            "artifacts": tuple(self.artifacts.keys()),
        }
