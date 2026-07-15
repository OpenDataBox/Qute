from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data_plane.tn.compute import TNCompute
from data_plane.tn.contraction import PhysicalTopologyGraph


def main() -> None:
    topo = PhysicalTopologyGraph(
        nodes=[
            {"id": "q00", "coord": (0, 0), "degree": 2, "neighbors": [(0, 1), (1, 0)], "partition_label": "p0"},
            {"id": "q01", "coord": (0, 1), "degree": 2, "neighbors": [(0, 0), (1, 1)], "partition_label": "p0"},
            {"id": "q10", "coord": (1, 0), "degree": 2, "neighbors": [(0, 0), (1, 1)], "partition_label": "p1"},
            {"id": "q11", "coord": (1, 1), "degree": 2, "neighbors": [(0, 1), (1, 0)], "partition_label": "p1"},
        ],
        edges=[
            {"qubits": ("q00", "q01"), "quality": 0.99, "cross_partition": False},
            {"qubits": ("q00", "q10"), "quality": 0.97, "cross_partition": True},
            {"qubits": ("q01", "q11"), "quality": 0.96, "cross_partition": True},
            {"qubits": ("q10", "q11"), "quality": 0.98, "cross_partition": False},
        ],
        coord_map={"q00": (0, 0), "q01": (0, 1), "q10": (1, 0), "q11": (1, 1)},
        quality_map={"q00": 0.99, "q01": 0.98, "q10": 0.97, "q11": 0.96},
    )
    partition = {"q00": "p0", "q01": "p0", "q10": "p1", "q11": "p1"}
    c = TNCompute(seed=7)
    bundle_main = c.plan_contraction_order(topology=topo, partition=partition, mode="main")
    bundle_compat = c.plan_contraction_order(topology=topo, partition=partition, mode="compat", window_size=2)

    print("main", bundle_main.strategy, len(bundle_main.local_orders), len(bundle_main.merge_plan.merge_levels), len(bundle_main.global_trace))
    print("compat", bundle_compat.strategy, len(bundle_compat.local_orders), len(bundle_compat.merge_plan.merge_levels), len(bundle_compat.global_trace))


if __name__ == "__main__":
    main()
