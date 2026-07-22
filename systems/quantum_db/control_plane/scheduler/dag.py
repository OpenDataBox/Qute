from __future__ import annotations

from collections import deque
from typing import Iterable, Mapping


class DAG:
    """
    In-memory DAG for task dependencies.
    Stores only graph structure; execution state is supplied externally.
    """

    __slots__ = ("_dependencies", "_dependents")

    def __init__(self) -> None:
        # node -> ordered-set(dependencies)
        self._dependencies: dict[str, dict[str, None]] = {}
        # node -> ordered-set(dependents)
        self._dependents: dict[str, dict[str, None]] = {}

    def add_node(self, node_id: str, dependencies: Iterable[str] = ()) -> None:
        if not node_id:
            raise ValueError("node_id must be non-empty")

        normalized_dependencies = tuple(dict.fromkeys(dependencies))
        if node_id in normalized_dependencies:
            raise ValueError(f"Self dependency is not allowed: {node_id}")

        self._ensure_node(node_id)
        old_dependencies = tuple(self._dependencies[node_id])

        # Remove existing incoming edges for in-place dependency update.
        for dependency in old_dependencies:
            self._dependents[dependency].pop(node_id, None)
        self._dependencies[node_id].clear()

        staged_dependencies: list[str] = []
        try:
            for dependency in normalized_dependencies:
                self._ensure_node(dependency)
                if self._has_path(node_id, dependency):
                    raise ValueError(
                        f"Cycle detected when adding edge {dependency} -> {node_id}"
                    )
                staged_dependencies.append(dependency)
        except Exception:
            # Roll back to old edges.
            for dependency in old_dependencies:
                self._dependencies[node_id][dependency] = None
                self._dependents[dependency][node_id] = None
            raise

        for dependency in staged_dependencies:
            self._dependencies[node_id][dependency] = None
            self._dependents[dependency][node_id] = None

    def remove_node(self, node_id: str) -> bool:
        if node_id not in self._dependencies:
            return False

        for dependency in tuple(self._dependencies[node_id]):
            self._dependents[dependency].pop(node_id, None)
        for dependent in tuple(self._dependents[node_id]):
            self._dependencies[dependent].pop(node_id, None)

        del self._dependencies[node_id]
        del self._dependents[node_id]
        return True

    def has_node(self, node_id: str) -> bool:
        return node_id in self._dependencies

    def nodes(self) -> tuple[str, ...]:
        return tuple(self._dependencies)

    def dependencies_of(self, node_id: str) -> tuple[str, ...]:
        return tuple(self._dependencies[self._require_node(node_id)])

    def dependents_of(self, node_id: str) -> tuple[str, ...]:
        return tuple(self._dependents[self._require_node(node_id)])

    def unresolved_dependencies(
        self, node_id: str, completed: Iterable[str] | Mapping[str, object]
    ) -> tuple[str, ...]:
        node_id = self._require_node(node_id)
        dependency_map = self._dependencies[node_id]
        if not dependency_map:
            return ()

        if isinstance(completed, set):
            done = completed
        elif isinstance(completed, Mapping):
            done = completed.keys()
        else:
            done = set(completed)
        return tuple(dep for dep in dependency_map if dep not in done)

    def dependencies_satisfied(
        self, node_id: str, completed: Iterable[str] | Mapping[str, object]
    ) -> bool:
        return not self.unresolved_dependencies(node_id, completed)

    def topological_sort(self, nodes: Iterable[str] | None = None) -> tuple[str, ...]:
        if nodes is None:
            ordered_nodes = tuple(self._dependencies)
        else:
            ordered_nodes = tuple(dict.fromkeys(nodes))
            for node_id in ordered_nodes:
                self._require_node(node_id)

        if not ordered_nodes:
            return ()

        node_set = set(ordered_nodes)
        indegree = {node_id: 0 for node_id in ordered_nodes}
        for node_id in ordered_nodes:
            for dependency in self._dependencies[node_id]:
                if dependency in node_set:
                    indegree[node_id] += 1

        queue = deque(node_id for node_id in ordered_nodes if indegree[node_id] == 0)
        result: list[str] = []

        while queue:
            node_id = queue.popleft()
            result.append(node_id)
            for dependent in self._dependents[node_id]:
                if dependent not in node_set:
                    continue
                indegree[dependent] -= 1
                if indegree[dependent] == 0:
                    queue.append(dependent)

        if len(result) != len(ordered_nodes):
            raise ValueError("Cycle detected in selected subgraph")
        return tuple(result)

    def _ensure_node(self, node_id: str) -> None:
        self._dependencies.setdefault(node_id, {})
        self._dependents.setdefault(node_id, {})

    def _require_node(self, node_id: str) -> str:
        if node_id not in self._dependencies:
            raise KeyError(f"Unknown node: {node_id}")
        return node_id

    def _has_path(self, start: str, target: str) -> bool:
        if start == target:
            return True
        queue = deque((start,))
        seen = {start}
        while queue:
            node_id = queue.popleft()
            for child in self._dependents.get(node_id, ()):
                if child == target:
                    return True
                if child not in seen:
                    seen.add(child)
                    queue.append(child)
        return False
