from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


@dataclass
class PhysicalTopologyGraph:
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    coord_map: dict[str, tuple[int, int]]
    quality_map: dict[str, float]


@dataclass
class Patch:
    patch_id: str
    member_qubits: list[str]
    internal_edges: list[tuple[str, str]]
    boundary_qubits: list[str]
    interface_edges: list[tuple[str, str]]
    patch_center: tuple[float, float]
    patch_quality_score: float
    hole_score: float
    local_order_id: str


@dataclass
class PatchAdjacency:
    src_patch: str
    dst_patch: str
    boundary_width: int
    routing_cost: float
    bridge_risk: float
    merge_priority: float


@dataclass
class LocalOrderPhase:
    id: str
    nodes: list[str]
    boundary: list[str]


@dataclass
class LocalOrder:
    patch_id: str
    leaf_phase: LocalOrderPhase
    chain_phase: LocalOrderPhase
    core_phase: LocalOrderPhase
    boundary_phase: LocalOrderPhase


@dataclass
class MergeLevel:
    level: int
    merge_pairs: list[tuple[str, str]]
    result_patch_id: str
    consumed_interfaces: int
    residual_boundary: int
    estimated_depth_increment: float


@dataclass
class MergePlan:
    merge_levels: list[MergeLevel] = field(default_factory=list)


@dataclass
class ExecutionOrderBundle:
    local_orders: list[LocalOrder]
    merge_plan: MergePlan
    global_trace: list[str]
    strategy: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "excutionOrderBundle": {
                "local_orders": [
                    {
                        "patch_id": lo.patch_id,
                        "localOrder": {
                            "leaf_phase": {"id": lo.leaf_phase.id, "nodes": lo.leaf_phase.nodes, "boundary": lo.leaf_phase.boundary},
                            "chain_phase": {"id": lo.chain_phase.id, "nodes": lo.chain_phase.nodes, "boundary": lo.chain_phase.boundary},
                            "core_phase": {"id": lo.core_phase.id, "nodes": lo.core_phase.nodes, "boundary": lo.core_phase.boundary},
                            "boundary_phase": {"id": lo.boundary_phase.id, "nodes": lo.boundary_phase.nodes, "boundary": lo.boundary_phase.boundary},
                        },
                    }
                    for lo in self.local_orders
                ],
                "merge_plan": {
                    "merge_levels": [
                        {
                            "level": lv.level,
                            "merge_pairs": lv.merge_pairs,
                            "result_patch_id": lv.result_patch_id,
                            "consumed_interfaces": lv.consumed_interfaces,
                            "residual_boundary": lv.residual_boundary,
                            "estimated_depth_increment": lv.estimated_depth_increment,
                        }
                        for lv in self.merge_plan.merge_levels
                    ]
                },
                "global_trace": list(self.global_trace),
                "strategy": self.strategy,
            }
        }


class TNContractionPlanner:
    """Patch 拓扑感知收缩规划：主/兼容两种 order。"""

    __slots__ = ()

    def build_patch_topology(self, topology: PhysicalTopologyGraph, partition: dict[str, str]) -> tuple[list[Patch], list[PatchAdjacency]]:
        patch_members: dict[str, list[str]] = {}
        for q in topology.coord_map:
            patch_members.setdefault(partition.get(q, "p0"), []).append(q)

        edge_pairs: list[tuple[str, str, float]] = []
        for edge in topology.edges:
            a, b = edge.get("qubits", (None, None))
            if a is None or b is None:
                continue
            edge_pairs.append((str(a), str(b), float(edge.get("quality", 1.0))))

        patches: list[Patch] = []
        for pid, members in sorted(patch_members.items()):
            mset = set(members)
            internal: list[tuple[str, str]] = []
            interfaces: list[tuple[str, str]] = []
            boundary: set[str] = set()
            qsum = 0.0
            qcnt = 0
            for a, b, q in edge_pairs:
                if a in mset and b in mset:
                    internal.append((a, b))
                    qsum += q
                    qcnt += 1
                elif a in mset or b in mset:
                    interfaces.append((a, b))
                    boundary.add(a if a in mset else b)
            center = self._center(members, topology.coord_map)
            possible_internal = max(1, len(members) * 2)
            hole_score = max(0.0, 1.0 - (len(internal) / possible_internal))
            patches.append(
                Patch(
                    patch_id=pid,
                    member_qubits=sorted(members),
                    internal_edges=internal,
                    boundary_qubits=sorted(boundary),
                    interface_edges=interfaces,
                    patch_center=center,
                    patch_quality_score=(qsum / qcnt) if qcnt else 0.0,
                    hole_score=hole_score,
                    local_order_id=f"{pid}-local",
                )
            )

        adjacency: list[PatchAdjacency] = []
        pindex = {p.patch_id: p for p in patches}
        patch_ids = sorted(pindex)
        for i, src in enumerate(patch_ids):
            for dst in patch_ids[i + 1 :]:
                w = self._interface_width(pindex[src], pindex[dst])
                if w <= 0:
                    continue
                cost = 1.0 / max(1, w)
                risk = (pindex[src].hole_score + pindex[dst].hole_score) / 2.0
                priority = w * (2.0 - risk)
                adjacency.append(PatchAdjacency(src, dst, w, cost, risk, priority))
        adjacency.sort(key=lambda x: x.merge_priority, reverse=True)
        return patches, adjacency

    def plan_main_order(self, patches: list[Patch], adjacency: list[PatchAdjacency]) -> ExecutionOrderBundle:
        local_orders = [self._build_local_order_patch_inward(p) for p in patches]
        merge_plan = self._build_hierarchical_merge(patches, adjacency)
        trace: list[str] = []
        for lo in local_orders:
            trace.extend([lo.leaf_phase.id, lo.chain_phase.id, lo.core_phase.id, lo.boundary_phase.id])
        for level in merge_plan.merge_levels:
            trace.append(f"merge-L{level.level}:{level.result_patch_id}")
        return ExecutionOrderBundle(local_orders=local_orders, merge_plan=merge_plan, global_trace=trace, strategy="patch_inward_hierarchical")

    def plan_compat_order(self, patches: list[Patch], window_size: int = 4) -> ExecutionOrderBundle:
        local_orders = [self._build_local_order_snake_window(p, window_size=window_size) for p in patches]
        merge_plan = self._build_balanced_merge([p.patch_id for p in patches])
        trace: list[str] = []
        for lo in local_orders:
            trace.extend([lo.leaf_phase.id, lo.chain_phase.id, lo.core_phase.id, lo.boundary_phase.id])
        for level in merge_plan.merge_levels:
            trace.append(f"merge-L{level.level}:{level.result_patch_id}")
        return ExecutionOrderBundle(local_orders=local_orders, merge_plan=merge_plan, global_trace=trace, strategy="snake_window_balanced")

    def _build_local_order_patch_inward(self, patch: Patch) -> LocalOrder:
        leaf_nodes = [q for q in patch.member_qubits if q not in patch.boundary_qubits]
        chain_nodes = list(patch.boundary_qubits)
        core_nodes = patch.member_qubits[: max(1, len(patch.member_qubits) // 3)]
        return LocalOrder(
            patch_id=patch.patch_id,
            leaf_phase=LocalOrderPhase(id=f"{patch.patch_id}.leaf_phase", nodes=leaf_nodes, boundary=patch.boundary_qubits),
            chain_phase=LocalOrderPhase(id=f"{patch.patch_id}.chain_phase", nodes=chain_nodes, boundary=patch.boundary_qubits),
            core_phase=LocalOrderPhase(id=f"{patch.patch_id}.core_phase", nodes=core_nodes, boundary=patch.boundary_qubits),
            boundary_phase=LocalOrderPhase(id=f"{patch.patch_id}.boundary_phase", nodes=patch.boundary_qubits, boundary=patch.boundary_qubits),
        )

    def _build_local_order_snake_window(self, patch: Patch, *, window_size: int) -> LocalOrder:
        snake = list(patch.member_qubits)
        windows: list[str] = []
        for i in range(0, len(snake), max(1, window_size)):
            windows.extend(snake[i : i + window_size])
        core = windows[: max(1, len(windows) // 2)]
        return LocalOrder(
            patch_id=patch.patch_id,
            leaf_phase=LocalOrderPhase(id=f"{patch.patch_id}.leaf_phase", nodes=snake, boundary=patch.boundary_qubits),
            chain_phase=LocalOrderPhase(id=f"{patch.patch_id}.chain_phase", nodes=windows, boundary=patch.boundary_qubits),
            core_phase=LocalOrderPhase(id=f"{patch.patch_id}.core_phase", nodes=core, boundary=patch.boundary_qubits),
            boundary_phase=LocalOrderPhase(id=f"{patch.patch_id}.boundary_phase", nodes=patch.boundary_qubits, boundary=patch.boundary_qubits),
        )

    def _build_hierarchical_merge(self, patches: list[Patch], adjacency: list[PatchAdjacency]) -> MergePlan:
        active = {p.patch_id for p in patches}
        levels: list[MergeLevel] = []
        lvl = 1
        for adj in adjacency:
            if adj.src_patch not in active or adj.dst_patch not in active:
                continue
            merged = f"{adj.src_patch}+{adj.dst_patch}"
            active.remove(adj.src_patch)
            active.remove(adj.dst_patch)
            active.add(merged)
            levels.append(MergeLevel(level=lvl, merge_pairs=[(adj.src_patch, adj.dst_patch)], result_patch_id=merged, consumed_interfaces=adj.boundary_width, residual_boundary=max(0, adj.boundary_width - 1), estimated_depth_increment=adj.routing_cost + adj.bridge_risk))
            lvl += 1
        if len(active) > 1:
            remain = sorted(active)
            levels.append(MergeLevel(level=lvl, merge_pairs=[(remain[0], remain[1])], result_patch_id=f"{remain[0]}+{remain[1]}", consumed_interfaces=1, residual_boundary=1, estimated_depth_increment=1.0))
        if not levels:
            levels.append(MergeLevel(level=0, merge_pairs=[], result_patch_id=patches[0].patch_id if patches else "none", consumed_interfaces=0, residual_boundary=0, estimated_depth_increment=0.0))
        return MergePlan(merge_levels=levels)

    def _build_balanced_merge(self, patch_ids: list[str]) -> MergePlan:
        current = list(sorted(patch_ids))
        levels: list[MergeLevel] = []
        level = 1
        while len(current) > 1:
            nxt: list[str] = []
            pairs: list[tuple[str, str]] = []
            depth = 0.0
            for i in range(0, len(current), 2):
                if i + 1 >= len(current):
                    nxt.append(current[i])
                    continue
                a, b = current[i], current[i + 1]
                pairs.append((a, b))
                mid = f"{a}+{b}"
                nxt.append(mid)
                depth += math.log2(3)
            levels.append(MergeLevel(level=level, merge_pairs=pairs, result_patch_id="|".join(nxt), consumed_interfaces=len(pairs), residual_boundary=max(0, len(nxt) - 1), estimated_depth_increment=depth))
            current = nxt
            level += 1
        return MergePlan(merge_levels=levels)

    def _center(self, members: list[str], coord_map: dict[str, tuple[int, int]]) -> tuple[float, float]:
        xs: list[int] = []
        ys: list[int] = []
        for q in members:
            x, y = coord_map.get(q, (0, 0))
            xs.append(x)
            ys.append(y)
        if not xs:
            return (0.0, 0.0)
        return (sum(xs) / len(xs), sum(ys) / len(ys))

    def _interface_width(self, src: Patch, dst: Patch) -> int:
        src_set = set(src.member_qubits)
        dst_set = set(dst.member_qubits)
        width = 0
        for a, b in src.interface_edges:
            if (a in src_set and b in dst_set) or (b in src_set and a in dst_set):
                width += 1
        return width
