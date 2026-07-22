from __future__ import annotations

import cmath
import math
import random
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Protocol

from data_plane.tn.page import TNPage, TNPageMetadata
from data_plane.tn.contraction import ExecutionOrderBundle, PhysicalTopologyGraph, TNContractionPlanner


@dataclass
class EncodingResult:
    encoded: list[list[complex]]
    kept_indices: list[int]
    ratio: float


class ALUType(str, Enum):
    WLOC = "wloc"
    WBRICK = "wbrick"
    WTREE = "wtree"
    WSTAR = "wstar"
    WSYM = "wsym"


@dataclass(slots=True)
class ALUPlan:
    input_dim: int
    expected_gate_type: str
    parallel_layers: int
    depth_estimate: int
    error_sensitivity_estimate: float
    alu_type: ALUType


@dataclass(slots=True)
class ALUResourceEstimate:
    num_atoms: int
    num_1q_gates: int
    num_2q_gates: int
    num_k_body_ops: int
    depth_estimate: int
    parallel_layers: int
    error_risk_score: float


class ALUExecutor(Protocol):
    alu_type: ALUType

    def build_plan(self, samples: Sequence[Any], config: dict[str, Any]) -> ALUPlan: ...

    def apply(self, page: TNPage, plan: ALUPlan) -> TNPage: ...

    def estimate_resources(self, plan: ALUPlan) -> ALUResourceEstimate: ...


class RuleBasedALUBase:
    alu_type: ALUType
    gate_type: str

    def build_plan(self, samples: Sequence[Any], config: dict[str, Any]) -> ALUPlan:
        num_sites = int(config.get("num_sites", 1))
        phys_dim = int(config.get("phys_dim", 2))
        input_dim = max(1, num_sites * phys_dim)
        layers = self._estimate_layers(num_sites)
        depth = max(1, layers * self._depth_factor())
        err = min(1.0, 0.08 + 0.02 * layers + 0.005 * phys_dim)
        return ALUPlan(
            input_dim=input_dim,
            expected_gate_type=self.gate_type,
            parallel_layers=layers,
            depth_estimate=depth,
            error_sensitivity_estimate=err,
            alu_type=self.alu_type,
        )

    def apply(self, page: TNPage, plan: ALUPlan) -> TNPage:
        page.artifacts["alu_selected"] = plan.alu_type.value
        page.artifacts["alu_plan"] = {
            "input_dim": plan.input_dim,
            "expected_gate_type": plan.expected_gate_type,
            "parallel_layers": plan.parallel_layers,
            "depth_estimate": plan.depth_estimate,
            "error_sensitivity_estimate": plan.error_sensitivity_estimate,
        }
        page.artifacts["alu_resources"] = asdict(self.estimate_resources(plan))
        return page

    def estimate_resources(self, plan: ALUPlan) -> ALUResourceEstimate:
        atoms = max(1, int(math.sqrt(plan.input_dim)))
        num_1q = atoms * 2
        num_2q = atoms * max(plan.parallel_layers - 1, 0)
        num_k = 0 if plan.expected_gate_type != "k-body" else max(1, atoms // 2)
        return ALUResourceEstimate(
            num_atoms=atoms,
            num_1q_gates=num_1q,
            num_2q_gates=num_2q,
            num_k_body_ops=num_k,
            depth_estimate=plan.depth_estimate,
            parallel_layers=plan.parallel_layers,
            error_risk_score=plan.error_sensitivity_estimate,
        )

    def _estimate_layers(self, num_sites: int) -> int:
        return max(1, math.ceil(math.log2(max(2, num_sites))))

    def _depth_factor(self) -> int:
        return 2


class WlocALUStrategy(RuleBasedALUBase):
    alu_type = ALUType.WLOC
    gate_type = "1q"


class WbrickALUStrategy(RuleBasedALUBase):
    alu_type = ALUType.WBRICK
    gate_type = "2q"


class WtreeALUStrategy(RuleBasedALUBase):
    alu_type = ALUType.WTREE
    gate_type = "k-body"

    def _depth_factor(self) -> int:
        return 3


class WstarALUStrategy(RuleBasedALUBase):
    alu_type = ALUType.WSTAR
    gate_type = "2q"


class WsymALUStrategy(RuleBasedALUBase):
    alu_type = ALUType.WSYM
    gate_type = "k-body"


class TNCompute:
    """TN 计算原语与 sample-to-MPS 构造流程（纯 Python，无外部依赖）。"""

    __slots__ = ("seed", "_rng", "_alu_strategies")

    def __init__(self, seed: int | None = None) -> None:
        self.seed = seed
        self._rng = random.Random(seed)
        self._alu_strategies: dict[ALUType, ALUExecutor] = {
            ALUType.WLOC: WlocALUStrategy(),
            ALUType.WBRICK: WbrickALUStrategy(),
            ALUType.WTREE: WtreeALUStrategy(),
            ALUType.WSTAR: WstarALUStrategy(),
            ALUType.WSYM: WsymALUStrategy(),
        }

    def encode_fft_topk(self, samples: Sequence[Any], keep_ratio: float = 0.25) -> EncodingResult:
        vectors = [self._flatten_numeric(sample) for sample in samples]
        if not vectors:
            raise ValueError("samples must not be empty")
        if not 0 < keep_ratio <= 1:
            raise ValueError("keep_ratio must be in (0, 1]")

        feature_len = len(vectors[0])
        if feature_len == 0:
            raise ValueError("sample vector must not be empty")
        if any(len(v) != feature_len for v in vectors):
            raise ValueError("all samples must have consistent flattened size")

        # 仅计算前 K 个低频分量，降低参数量并保持多尺度信息。
        k = max(1, int(math.ceil(feature_len * keep_ratio)), int(math.ceil(math.log2(feature_len + 1))))
        spectrum = [self._dft_prefix(v, k) for v in vectors]

        amp_mean = [0.0] * k
        for coeffs in spectrum:
            for i, c in enumerate(coeffs):
                amp_mean[i] += abs(c)
        amp_mean = [x / len(spectrum) for x in amp_mean]

        keep = k
        ranked = sorted(range(k), key=lambda i: amp_mean[i], reverse=True)
        kept_indices = sorted(ranked[:keep])
        encoded = [[coeffs[i] for i in kept_indices] for coeffs in spectrum]
        return EncodingResult(encoded=encoded, kept_indices=kept_indices, ratio=float(keep_ratio))

    def build_data_graph(self, features: Sequence[Sequence[complex]], corr_threshold: float = 0.1) -> list[tuple[int, int, float]]:
        matrix = [[float(v.real) for v in row] for row in features]
        if not matrix or len(matrix[0]) < 2:
            return []

        n = len(matrix)
        f = len(matrix[0])
        columns = [[matrix[r][c] for r in range(n)] for c in range(f)]
        edges: list[tuple[int, int, float]] = []
        for i in range(f):
            for j in range(i + 1, f):
                weight = abs(self._pearson(columns[i], columns[j]))
                if math.isfinite(weight) and weight >= corr_threshold:
                    edges.append((i, j, weight))
        return edges

    def fit_mps_from_samples(
        self,
        samples: Sequence[Any],
        *,
        page_id: str,
        num_sites: int,
        phys_dim: int = 8,
        chi_max: int = 16,
        trunc_eps: float = 1e-4,
        keep_ratio: float = 0.25,
        alu_type: ALUType | str = ALUType.WLOC,
    ) -> TNPage:
        """从样本直接构造初始 MPS（避免显式指数张量）。"""
        enc = self.encode_fft_topk(samples, keep_ratio=keep_ratio)
        projected = self._project_to_sites([[v.real for v in row] for row in enc.encoded], num_sites=num_sites)
        discrete = self._discretize(projected, bins=phys_dim)

        singles = self._single_probs(discrete, phys_dim)
        bonds = self._bond_dims(discrete, phys_dim=phys_dim, chi_max=chi_max, trunc_eps=trunc_eps)
        tensors = self._build_chain_tensors(singles, bonds)

        metadata = TNPageMetadata(
            page_id=page_id,
            layout="mps",
            physical_dims=tuple(phys_dim for _ in range(num_sites)),
            bond_dims=tuple(bonds),
            encoding="fft_topk",
            extra={
                "keep_ratio": keep_ratio,
                "fft_kept": len(enc.kept_indices),
                "chi_max": chi_max,
                "trunc_eps": trunc_eps,
            },
        )
        page = TNPage(metadata=metadata, tensors=tensors)
        graph = self.build_data_graph(enc.encoded)
        page.update_stats(samples=float(len(samples)), locality=self.measure_locality(graph))
        page.artifacts["fft_kept_indices"] = list(enc.kept_indices)
        page.artifacts["graph_data_edges"] = graph
        return self._execute_alu_pipeline(
            page=page,
            samples=samples,
            config={"num_sites": num_sites, "phys_dim": phys_dim, "chi_max": chi_max, "trunc_eps": trunc_eps},
            alu_type=alu_type,
        )

    def slice(self, page: TNPage, *, start: int = 0, stop: int | None = None) -> list[Any]:
        return page.tensors[start:stop]

    def sample(self, page: TNPage, num_samples: int = 1) -> list[int]:
        if num_samples <= 0:
            raise ValueError("num_samples must be positive")
        if not page.metadata.physical_dims:
            return []
        draws: list[int] = []
        for _ in range(num_samples):
            for site in page.tensors:
                probs = [max(float(v[0]), 0.0) for v in site[0]] if site and site[0] else []
                if not probs:
                    draws.append(self._rng.randrange(page.metadata.physical_dims[0]))
                    continue
                total = sum(probs)
                if total <= 0:
                    draws.append(self._rng.randrange(len(probs)))
                    continue
                r = self._rng.random() * total
                s = 0.0
                idx = 0
                for i, p in enumerate(probs):
                    s += p
                    if s >= r:
                        idx = i
                        break
                draws.append(idx)
        return draws

    def reconstruct(self, page: TNPage, *, mode: str = "shape") -> Any:
        if mode == "shape":
            return {
                "num_tensors": len(page.tensors),
                "physical_dims": page.metadata.physical_dims,
                "bond_dims": page.metadata.bond_dims,
            }
        if mode == "summary":
            return page.summary()
        raise ValueError(f"unsupported reconstruct mode: {mode}")

    def plan_contraction_order(
        self,
        *,
        topology: PhysicalTopologyGraph,
        partition: dict[str, str],
        mode: str = "main",
        window_size: int = 4,
    ) -> ExecutionOrderBundle:
        planner = TNContractionPlanner()
        patches, adjacency = planner.build_patch_topology(topology, partition)
        if mode == "main":
            return planner.plan_main_order(patches, adjacency)
        if mode == "compat":
            return planner.plan_compat_order(patches, window_size=window_size)
        raise ValueError(f"unsupported contraction mode: {mode}")

    def _execute_alu_pipeline(
        self,
        *,
        page: TNPage,
        samples: Sequence[Any],
        config: dict[str, Any],
        alu_type: ALUType | str,
    ) -> TNPage:
        selected = ALUType(alu_type) if isinstance(alu_type, str) else alu_type
        strategy = self._alu_strategies[selected]
        plan = strategy.build_plan(samples=samples, config=config)
        return strategy.apply(page=page, plan=plan)


    def estimate_probability(self, page: TNPage, sample: Sequence[float]) -> float:
        flattened = self._flatten_numeric(sample)
        if not flattened:
            return 0.0
        phys = page.metadata.physical_dims[0] if page.metadata.physical_dims else 1
        probs = 1.0
        for i, tensor in enumerate(page.tensors):
            value = flattened[min(i, len(flattened) - 1)]
            idx = int(abs(value) * phys) % phys
            # tensor[0][idx][0] 约等价于边缘概率近似
            p = float(tensor[0][idx][0]) if tensor and tensor[0] and tensor[0][idx] else 1.0 / phys
            probs *= max(p, 1e-9)
        return probs

    def approximate_aggregate(self, samples: Sequence[Any], *, agg: str = "mean") -> float:
        vectors = [self._flatten_numeric(s) for s in samples]
        if not vectors:
            raise ValueError("samples must not be empty")
        merged = [v for row in vectors for v in row]
        if agg == "mean":
            return sum(merged) / len(merged)
        if agg == "sum":
            return sum(merged)
        if agg == "var":
            mean = sum(merged) / len(merged)
            return sum((x - mean) ** 2 for x in merged) / len(merged)
        raise ValueError(f"unsupported aggregate: {agg}")

    def estimate_selectivity(self, samples: Sequence[Any], predicate: callable) -> float:
        total = 0
        hit = 0
        for s in samples:
            total += 1
            if predicate(s):
                hit += 1
        return 0.0 if total == 0 else hit / total

    def similarity(self, a: Sequence[float], b: Sequence[float]) -> float:
        va = self._flatten_numeric(a)
        vb = self._flatten_numeric(b)
        n = min(len(va), len(vb))
        if n == 0:
            return 0.0
        dot = sum(va[i] * vb[i] for i in range(n))
        na = math.sqrt(sum(va[i] * va[i] for i in range(n)))
        nb = math.sqrt(sum(vb[i] * vb[i] for i in range(n)))
        if na == 0.0 or nb == 0.0:
            return 0.0
        return dot / (na * nb)

    def measure_locality(self, adjacency: Sequence[tuple[int, int, float]], radius: int = 1) -> float:
        if radius <= 0:
            raise ValueError("radius must be positive")
        total = 0.0
        local = 0.0
        for i, j, weight in adjacency:
            w = float(weight)
            total += w
            if abs(i - j) <= radius:
                local += w
        return 1.0 if total == 0 else local / total

    def _flatten_numeric(self, value: Any) -> list[float]:
        if isinstance(value, (int, float)):
            return [float(value)]
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            out: list[float] = []
            for item in value:
                out.extend(self._flatten_numeric(item))
            return out
        raise TypeError(f"unsupported sample item type: {type(value)!r}")

    def _dft_prefix(self, values: Sequence[float], k: int) -> list[complex]:
        n = len(values)
        out: list[complex] = []
        for freq in range(k):
            coeff = 0j
            for t, x in enumerate(values):
                coeff += x * cmath.exp(-2j * math.pi * freq * t / n)
            out.append(coeff)
        return out

    def _pearson(self, x: Sequence[float], y: Sequence[float]) -> float:
        n = len(x)
        if n == 0:
            return 0.0
        mx = sum(x) / n
        my = sum(y) / n
        num = sum((a - mx) * (b - my) for a, b in zip(x, y, strict=False))
        denx = math.sqrt(sum((a - mx) ** 2 for a in x))
        deny = math.sqrt(sum((b - my) ** 2 for b in y))
        if denx == 0.0 or deny == 0.0:
            return 0.0
        return num / (denx * deny)

    def _project_to_sites(self, features: Sequence[Sequence[float]], *, num_sites: int) -> list[list[float]]:
        if num_sites <= 0:
            raise ValueError("num_sites must be positive")
        n = len(features)
        f = len(features[0])
        bounds = [round(i * f / num_sites) for i in range(num_sites + 1)]
        projected: list[list[float]] = [[0.0] * num_sites for _ in range(n)]
        for s in range(num_sites):
            l, r = bounds[s], bounds[s + 1]
            if l >= f:
                l = f - 1
            if r <= l:
                r = min(l + 1, f)
            for i in range(n):
                chunk = features[i][l:r]
                if not chunk:
                    chunk = [features[i][min(l, f - 1)]]
                projected[i][s] = sum(chunk) / len(chunk)
        return projected

    def _discretize(self, values: Sequence[Sequence[float]], *, bins: int) -> list[list[int]]:
        n = len(values)
        m = len(values[0])
        out = [[0] * m for _ in range(n)]
        for col in range(m):
            column = sorted(row[col] for row in values)
            thresholds = [column[min(len(column) - 1, int((q / bins) * (len(column) - 1)))] for q in range(1, bins)]
            for i in range(n):
                val = values[i][col]
                idx = 0
                while idx < len(thresholds) and val > thresholds[idx]:
                    idx += 1
                out[i][col] = idx
        return out

    def _single_probs(self, discrete: Sequence[Sequence[int]], phys_dim: int) -> list[list[float]]:
        n = len(discrete)
        sites = len(discrete[0])
        probs: list[list[float]] = []
        for s in range(sites):
            hist = [1e-6] * phys_dim
            for row in discrete:
                hist[row[s]] += 1.0
            total = n + phys_dim * 1e-6
            probs.append([h / total for h in hist])
        return probs

    def _bond_dims(self, discrete: Sequence[Sequence[int]], *, phys_dim: int, chi_max: int, trunc_eps: float) -> list[int]:
        sites = len(discrete[0])
        bonds: list[int] = []
        for s in range(sites - 1):
            joint = [[1e-9] * phys_dim for _ in range(phys_dim)]
            for row in discrete:
                joint[row[s]][row[s + 1]] += 1.0
            total = sum(sum(r) for r in joint)
            pxy = [[v / total for v in row] for row in joint]
            px = [sum(row) for row in pxy]
            py = [sum(pxy[i][j] for i in range(phys_dim)) for j in range(phys_dim)]

            mi = 0.0
            for i in range(phys_dim):
                for j in range(phys_dim):
                    p = pxy[i][j]
                    q = px[i] * py[j]
                    if p > 0 and q > 0:
                        mi += p * math.log(p / q + 1e-12)
            entropy_x = -sum(p * math.log(p + 1e-12) for p in px)
            entropy_y = -sum(p * math.log(p + 1e-12) for p in py)
            entropy_norm = max(0.0, min(1.0, ((entropy_x + entropy_y) / 2.0) / math.log(max(2, phys_dim))))
            mi_norm = max(0.0, min(1.0, mi / math.log(max(2, phys_dim))))
            rank_pressure = math.sqrt(mi_norm) * (entropy_norm ** 1.5)
            raw = 1 + int(round((chi_max - 1) * rank_pressure + entropy_norm * trunc_eps))
            bonds.append(max(1, min(chi_max, raw)))
        return bonds

    def _build_chain_tensors(self, singles: Sequence[Sequence[float]], bonds: Sequence[int]) -> list[list[list[list[float]]]]:
        n = len(singles)
        if n == 1:
            return [[[list(singles[0])]]]

        tensors: list[list[list[list[float]]]] = []
        left_bond = 1
        for i, prob in enumerate(singles):
            right_bond = 1 if i == n - 1 else bonds[i]
            tensor: list[list[list[float]]] = []
            for _ in range(left_bond):
                physical: list[list[float]] = []
                for p in prob:
                    physical.append([p / right_bond] * right_bond)
                tensor.append(physical)
            tensors.append(tensor)
            left_bond = right_bond
        return tensors
