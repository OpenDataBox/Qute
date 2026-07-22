from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any


class TNMode(str, Enum):
    MPS_LINEAR = "mps_linear"
    TREE = "tree"
    NATIVE = "native_mapping"


@dataclass
class BuildStats:
    mode: TNMode
    qubits: int
    depth: int
    fidelity: float
    notes: dict[str, Any]


def estimate_qubits_depth(mode: TNMode, num_sites: int, phys_dim: int, bond_dims: tuple[int, ...]) -> tuple[int, int]:
    effective_scalars = max(1, num_sites * phys_dim + sum(int(dim) for dim in bond_dims))
    index_qubits = max(1, int(math.ceil(math.log2(max(2, effective_scalars)))))
    value_precision_qubits = 8
    site_qubits = max(1, int(math.ceil(math.log2(max(2, num_sites)))))
    phys_qubits = max(1, int(math.ceil(math.log2(max(2, phys_dim)))))
    max_bond = max((int(b) for b in bond_dims), default=1)
    bond_qubits = max(1, int(math.ceil(math.log2(max(2, max_bond)))))
    all_core_qubits = 0
    max_core_qubits = 1
    max_core_payload_scalars = 1
    total_core_payload_scalars = 0
    for core_idx in range(num_sites):
        left_bond = 1 if core_idx == 0 else (int(bond_dims[core_idx - 1]) if core_idx - 1 < len(bond_dims) else 1)
        right_bond = 1 if core_idx >= len(bond_dims) else int(bond_dims[core_idx])
        left_bond_qubits = 0 if core_idx == 0 else max(1, int(math.ceil(math.log2(max(2, left_bond)))))
        right_bond_qubits = 0 if core_idx == num_sites - 1 else max(1, int(math.ceil(math.log2(max(2, right_bond)))))
        core_qubits = phys_qubits + left_bond_qubits + right_bond_qubits + value_precision_qubits
        core_payload_scalars = phys_dim + (0 if core_idx == 0 else left_bond) + (0 if core_idx == num_sites - 1 else right_bond)
        all_core_qubits += core_qubits
        max_core_qubits = max(max_core_qubits, core_qubits)
        max_core_payload_scalars = max(max_core_payload_scalars, core_payload_scalars)
        total_core_payload_scalars += core_payload_scalars
    core_address_auxiliary_qubits = site_qubits * num_sites
    if mode == TNMode.NATIVE:
        qubits = index_qubits + value_precision_qubits + effective_scalars
        depth = effective_scalars + 1
    elif mode == TNMode.MPS_LINEAR:
        qubits = all_core_qubits + core_address_auxiliary_qubits
        depth = max_core_payload_scalars + max(0, num_sites - 1)
    else:
        qubits = all_core_qubits + core_address_auxiliary_qubits + site_qubits
        depth = max_core_payload_scalars + int(math.ceil(math.log2(max(2, num_sites))))
    return qubits, max(1, depth)
