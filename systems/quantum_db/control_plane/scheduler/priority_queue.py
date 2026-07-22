"""Stable multi-priority queue usable by schedulers that need explicit requeueing."""
from __future__ import annotations

from heapq import heappop, heappush
from itertools import count
from typing import Any


class PriorityQueue:
    __slots__ = ("_heap", "_entries", "_sequence", "_front_sequence")

    def __init__(self) -> None:
        self._heap: list[tuple[int, int, str, Any]] = []
        self._entries: dict[str, tuple[int, int, str, Any]] = {}
        self._sequence = count()
        self._front_sequence = 0

    def push(self, item_id: str, payload: Any = None, *, priority: int = 0, front: bool = False) -> None:
        if not item_id:
            raise ValueError("item_id must be non-empty")
        self.remove(item_id)
        if front:
            self._front_sequence -= 1
            sequence = self._front_sequence
        else:
            sequence = next(self._sequence)
        entry = (-int(priority), sequence, item_id, payload)
        self._entries[item_id] = entry
        heappush(self._heap, entry)

    def requeue(self, item_id: str, *, priority: int | None = None, front: bool = True) -> None:
        entry = self._entries.get(item_id)
        if entry is None:
            raise KeyError(item_id)
        self.push(item_id, entry[3], priority=-entry[0] if priority is None else priority, front=front)

    def remove(self, item_id: str) -> bool:
        return self._entries.pop(item_id, None) is not None

    def pop(self) -> tuple[str, Any] | None:
        while self._heap:
            entry = heappop(self._heap)
            item_id = entry[2]
            if self._entries.get(item_id) != entry:
                continue
            del self._entries[item_id]
            return item_id, entry[3]
        return None

    def __len__(self) -> int:
        return len(self._entries)
