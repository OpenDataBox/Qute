from __future__ import annotations

from dataclasses import dataclass, field
from heapq import heappop, heappush
from itertools import count
from typing import Any, Protocol

from control_plane.scheduler.state_store import SchedulerStateStore

PENDING = "pending"
RUNNING = "running"
FINISHED = "finished"
FAILED = "failed"
CANCELLED = "cancelled"
TERMINAL_STATES = {FINISHED, FAILED, CANCELLED}


@dataclass(frozen=True)
class Task:
    task_id: str
    priority: int = 0
    dependencies: tuple[str, ...] = ()
    payload: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class TaskRecord:
    task: Task
    state: str
    sequence: int
    submitted_at: float


class DependencyGraph(Protocol):
    def add(self, task_id: str, dependencies: tuple[str, ...]) -> bool: ...

    def mark_done(self, task_id: str) -> tuple[str, ...]: ...


class ReadyQueue(Protocol):
    def push(self, task_id: str, priority: int, sequence: int) -> None: ...

    def pop_many(self, limit: int) -> list[str]: ...


class SchedulePolicy(Protocol):
    def choose(self, task_ids: list[str], records: dict[str, TaskRecord]) -> list[str]: ...


class _DefaultDependencyGraph:
    __slots__ = ("_children", "_remaining")

    def __init__(self) -> None:
        self._children: dict[str, list[str]] = {}
        self._remaining: dict[str, int] = {}

    def add(self, task_id: str, dependencies: tuple[str, ...]) -> bool:
        dep_count = len(dependencies)
        self._remaining[task_id] = dep_count
        if dep_count == 0:
            return True
        for dependency in dependencies:
            self._children.setdefault(dependency, []).append(task_id)
        return False

    def mark_done(self, task_id: str) -> tuple[str, ...]:
        unlocked: list[str] = []
        for child_id in self._children.pop(task_id, ()):  # parent entry can be absent
            remaining = self._remaining.get(child_id, 0) - 1
            self._remaining[child_id] = remaining
            if remaining == 0:
                unlocked.append(child_id)
        return tuple(unlocked)


class _DefaultReadyQueue:
    __slots__ = ("_heap",)

    def __init__(self) -> None:
        self._heap: list[tuple[int, int, str]] = []

    def push(self, task_id: str, priority: int, sequence: int) -> None:
        heappush(self._heap, (-priority, sequence, task_id))

    def pop_many(self, limit: int) -> list[str]:
        out: list[str] = []
        while self._heap and len(out) < limit:
            _, _, task_id = heappop(self._heap)
            out.append(task_id)
        return out


class _DefaultPolicy:
    __slots__ = ()

    def choose(self, task_ids: list[str], records: dict[str, TaskRecord]) -> list[str]:
        return task_ids


class Scheduler:
    __slots__ = (
        "_records",
        "_graph",
        "_queue",
        "_policy",
        "_clock",
        "_sequence",
        "_state_store",
    )

    def __init__(
        self,
        graph: DependencyGraph | None = None,
        ready_queue: ReadyQueue | None = None,
        policy: SchedulePolicy | None = None,
        clock: Any | None = None,
    ) -> None:
        self._records: dict[str, TaskRecord] = {}
        self._graph = graph or _DefaultDependencyGraph()
        self._queue = ready_queue or _DefaultReadyQueue()
        self._policy = policy or _DefaultPolicy()
        self._clock = clock
        self._sequence = count()
        self._state_store = SchedulerStateStore()

    def submit(
        self,
        task_id: str,
        *,
        priority: int = 0,
        dependencies: tuple[str, ...] | list[str] = (),
        payload: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> Task:
        if task_id in self._records:
            raise ValueError(f"Task already exists: {task_id}")

        normalized_dependencies = tuple(dict.fromkeys(dependencies))
        task = Task(
            task_id=task_id,
            priority=priority,
            dependencies=normalized_dependencies,
            payload=payload,
            metadata=metadata or {},
        )
        sequence = next(self._sequence)
        submitted_at = (
            self._clock.time()
            if self._clock is not None and hasattr(self._clock, "time")
            else 0.0
        )
        self._records[task_id] = TaskRecord(
            task=task,
            state=PENDING,
            sequence=sequence,
            submitted_at=submitted_at,
        )
        self._state_store.set_state(task_id, PENDING)
        if self._graph.add(task_id, normalized_dependencies):
            self._queue.push(task_id, priority, sequence)
        return task

    def dispatch(self, limit: int = 1) -> list[Task]:
        if limit <= 0:
            return []

        candidate_ids = self._queue.pop_many(limit)
        chosen_ids = self._policy.choose(candidate_ids, self._records)
        dispatched: list[Task] = []

        for task_id in chosen_ids:
            record = self._records.get(task_id)
            if record is None or record.state != PENDING:
                continue
            record.state = RUNNING
            self._state_store.set_state(task_id, RUNNING)
            dispatched.append(record.task)
        return dispatched

    def finish(self, task_id: str, *, success: bool = True) -> tuple[str, ...]:
        record = self._records.get(task_id)
        if record is None:
            raise KeyError(f"Unknown task: {task_id}")
        if record.state not in {RUNNING, PENDING}:
            return ()

        record.state = FINISHED if success else FAILED
        self._state_store.set_state(task_id, record.state)
        if not success:
            return ()

        unlocked = self._graph.mark_done(task_id)
        for unlocked_task_id in unlocked:
            unlocked_record = self._records.get(unlocked_task_id)
            if unlocked_record is None or unlocked_record.state != PENDING:
                continue
            self._queue.push(
                unlocked_task_id,
                unlocked_record.task.priority,
                unlocked_record.sequence,
            )
        return unlocked

    def cancel(self, task_id: str) -> bool:
        record = self._records.get(task_id)
        if record is None or record.state in TERMINAL_STATES:
            return False
        record.state = CANCELLED
        self._state_store.set_state(task_id, CANCELLED)
        return True

    def execution_backend_for(self, task_id: str) -> str:
        """Execution 后段部署决定：由 control plane scheduler 统一裁决。"""
        record = self._records.get(task_id)
        if record is None:
            raise KeyError(f"Unknown task: {task_id}")
        backend = str(record.task.metadata.get("execution_backend", "cpu"))
        self._state_store.log(task_id, "execution_backend_for", {"backend": backend})
        return backend

    def state_logs(self, task_id: str | None = None) -> list[Any]:
        return self._state_store.get_logs(task_id=task_id)

    def recycle(self, limit: int | None = None) -> int:
        reclaimed = 0
        for task_id, record in tuple(self._records.items()):
            if record.state not in TERMINAL_STATES:
                continue
            del self._records[task_id]
            reclaimed += 1
            if limit is not None and reclaimed >= limit:
                break
        return reclaimed

    def state_of(self, task_id: str) -> str:
        record = self._records.get(task_id)
        if record is None:
            raise KeyError(f"Unknown task: {task_id}")
        return record.state

    def size(self) -> int:
        return len(self._records)
