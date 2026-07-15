from __future__ import annotations

from pathlib import Path
from typing import Any


class ExperimentDocReader:
    """部署在 control plane，经 bus 解耦访问实验数据文档。"""

    __slots__ = ("root",)

    def __init__(self, root: str = "train-test-data") -> None:
        self.root = Path(root)

    def read(self, relative_path: str) -> dict[str, Any]:
        path = (self.root / relative_path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"experiment doc not found: {relative_path}")
        text = path.read_text(encoding="utf-8", errors="ignore")
        return {"path": str(path), "size": len(text), "preview": text[:256]}

    def execute(self, action: str, payload: Any, metadata: dict[str, Any] | None = None) -> Any:
        data = payload if isinstance(payload, dict) else {}
        if action == "read":
            return self.read(str(data.get("path", "")))
        raise ValueError(f"unsupported experiment-doc action: {action}")
