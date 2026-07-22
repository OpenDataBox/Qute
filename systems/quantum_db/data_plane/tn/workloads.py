from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from data_plane.tn.compute import TNCompute
from data_plane.tn.page import TNPage
from data_plane.tn.page_manager import TNPageManager
from data_plane.tn.modes import TNMode, estimate_qubits_depth


@dataclass
class WorkloadConfig:
    num_sites: int = 16
    phys_dim: int = 8
    chi_max: int = 16
    keep_ratio: float = 0.25
    alu_components: tuple[str, ...] = (
        "adder",
        "multiplier",
        "divider",
        "fma",
        "comparator",
    )
    alu_mode: Literal["auto", "manual", "hybrid"] = "auto"
    primary_alu: str = "none"
    selection_objective: str = "fidelity_storage_depth"
    hardware_profile: dict[str, Any] | None = None
    evaluation_weights: dict[str, float] | None = None
    tn_mode: Literal["mps_linear", "tree", "native_mapping"] = "mps_linear"

    @property
    def candidate_alus(self) -> tuple[str, ...]:
        """Backward-compatible alias for older experiment scripts/configs."""
        return self.alu_components


class TNWorkloadService:
    """解耦后的 TN workload 功能集；语义层通过此类调用。"""

    __slots__ = ("compute", "page_manager", "config")

    def __init__(self, *, config: WorkloadConfig | None = None, seed: int | None = None) -> None:
        self.compute = TNCompute(seed=seed)
        self.page_manager = TNPageManager()
        self.config = config or WorkloadConfig()

    def create_page(self, *, dataset: str, samples: list[list[float]]) -> TNPage:
        selection = self._select_alu(samples)
        page = self.compute.fit_mps_from_samples(
            samples,
            page_id=f"experiment:{dataset}",
            num_sites=self.config.num_sites,
            phys_dim=self.config.phys_dim,
            chi_max=self.config.chi_max,
            keep_ratio=self.config.keep_ratio,
        )
        # three-mode support: mps linear / tree organization / native mapping
        tn_mode = TNMode(self.config.tn_mode)
        page.metadata.layout = "tree" if tn_mode is TNMode.TREE else "mps"
        page.metadata.extra["tn_mode"] = tn_mode.value
        if tn_mode is TNMode.NATIVE:
            page.metadata.encoding = "native_mapping"
            page.metadata.extra["native_mapping"] = {"enabled": True, "columns": len(samples[0]) if samples else 0}
        qubits, depth = estimate_qubits_depth(tn_mode, self.config.num_sites, self.config.phys_dim, page.metadata.bond_dims)
        page.stats["qubits_required"] = float(qubits)
        page.stats["depth_estimate"] = float(depth)
        resource_estimate = self._estimate_resources(page)
        page.metadata.extra["alu_selection"] = selection
        page.metadata.extra["resource_estimate"] = resource_estimate
        page.artifacts["alu_selection_log"] = self._build_selection_log(dataset=dataset, selection=selection)
        page.stats.update({f"resource_{k}": float(v) for k, v in resource_estimate.items()})
        self.page_manager.upsert(page)
        self.page_manager.release(page.page_id)
        return self.page_manager.load(page.page_id)

    def _select_alu(self, samples: list[list[float]]) -> dict[str, Any]:
        allowed = ("wloc", "wbrick", "wtree", "wstar", "wsym")
        candidates = [a for a in self.config.candidate_alus if a in allowed]
        if not candidates:
            candidates = ["wloc"]

        width = len(samples[0]) if samples and samples[0] else 0
        dependency = self.cross_column_dependency(samples)
        prior_scores = {
            "wloc": 1.0 if dependency >= 0.35 else 0.55,
            "wbrick": 0.7,
            "wtree": 0.95 if width >= 16 else 0.6,
            "wstar": 0.85 if width <= 6 else 0.45,
            "wsym": 0.9 if dependency <= 0.2 else 0.5,
        }

        hardware = {
            "supports_k_body": False,
            "max_parallel_pairs": 2,
            "ancilla_reuse": True,
            "blockade_radius_class": "medium",
        }
        if self.config.hardware_profile:
            hardware.update(self.config.hardware_profile)

        weights = {"fidelity": 0.4, "storage": 0.2, "depth": 0.2, "error": 0.2}
        if self.config.evaluation_weights:
            weights.update(self.config.evaluation_weights)

        scored: list[dict[str, Any]] = []
        for alu in candidates:
            fidelity = prior_scores[alu]
            storage = 1.0 - (0.1 if alu == "wtree" else 0.35 if alu == "wstar" else 0.2)
            depth = 0.9 if alu in {"wloc", "wbrick"} else 0.6
            error = max(0.0, 1.0 - fidelity)
            score = fidelity * weights["fidelity"] + storage * weights["storage"] + depth * weights["depth"] + (1 - error) * weights["error"]
            scored.append({"alu": alu, "score": round(score, 6), "fidelity": fidelity, "storage": storage, "depth": depth, "error": error})

        scored.sort(key=lambda x: x["score"], reverse=True)
        selected = scored[0]["alu"]
        if self.config.alu_mode == "manual":
            selected = self.config.primary_alu
        elif self.config.alu_mode == "hybrid" and self.config.primary_alu != "none":
            selected = self.config.primary_alu if any(s["alu"] == self.config.primary_alu for s in scored[:2]) else selected

        reason_bits = []
        if dependency >= 0.35:
            reason_bits.append("局域相关")
        if width >= 16:
            reason_bits.append("树形")
        if dependency <= 0.2:
            reason_bits.append("对称")
        reason_bits.append("约束")

        return {
            "mode": self.config.alu_mode,
            "objective": self.config.selection_objective,
            "selected_alu": selected,
            "primary_alu": self.config.primary_alu,
            "candidate_scores": scored,
            "hardware_profile": hardware,
            "selection_reason": "结构先验匹配：" + "/".join(reason_bits),
        }

    def _build_selection_log(self, *, dataset: str, selection: dict[str, Any]) -> dict[str, Any]:
        return {
            "ts": time.time(),
            "dataset": dataset,
            "selected_alu": selection["selected_alu"],
            "mode": selection["mode"],
            "objective": selection["objective"],
            "selection_reason": selection["selection_reason"],
            "candidate_scores": selection["candidate_scores"],
        }

    def _estimate_resources(self, page: TNPage) -> dict[str, int | float]:
        num_tensors = len(page.tensors)
        total_params = 0
        for t in page.tensors:
            for left in t:
                for phys in left:
                    total_params += len(phys)
        estimated_depth = max(1, int(math.ceil(math.log2(max(2, num_tensors)))))
        estimated_peak_pairs = min(
            int((self.config.hardware_profile or {}).get("max_parallel_pairs", 2)),
            max(1, num_tensors // 2),
        )
        return {
            "num_tensors": num_tensors,
            "total_params": total_params,
            "estimated_depth": estimated_depth,
            "estimated_peak_parallel_pairs": estimated_peak_pairs,
        }

    def distribution_sampling(self, page: TNPage, *, num_samples: int = 64) -> list[int]:
        return self.compute.sample(page, num_samples=num_samples)

    def approximate_aggregate(self, samples: list[list[float]]) -> dict[str, float]:
        mean_est = self.compute.approximate_aggregate(samples, agg="mean")
        var_est = self.compute.approximate_aggregate(samples, agg="var")
        mean_gt = sum(sum(r) for r in samples) / max(1, sum(len(r) for r in samples))
        var_gt = sum((v - mean_gt) ** 2 for r in samples for v in r) / max(1, sum(len(r) for r in samples))
        return {"estimated_mean": mean_est, "ground_truth_mean": mean_gt, "estimated_var": var_est, "ground_truth_var": var_gt}

    def likelihood_estimation(self, page: TNPage, sample: list[float]) -> float:
        return self.compute.estimate_probability(page, sample)

    def multi_attribute_selectivity(self, samples: list[list[float]], predicate: Callable[[list[float]], bool]) -> dict[str, float]:
        est = self.compute.estimate_selectivity(samples, predicate)
        gt = sum(1 for row in samples if predicate(row)) / max(1, len(samples))
        return {"estimated": est, "ground_truth": gt}

    def sampling(self, page: TNPage, *, num_samples: int = 16) -> list[int]:
        return self.compute.sample(page, num_samples=num_samples)

    def similarity(self, a: list[float], b: list[float]) -> float:
        return self.compute.similarity(a, b)

    def compression_ratio(self, page: TNPage, samples: list[list[float]]) -> float:
        raw_values = sum(len(s) for s in samples)
        raw_bytes = raw_values * 8
        params = 0
        for t in page.tensors:
            for left in t:
                for phys in left:
                    params += len(phys)
        return raw_bytes / max(params * 8, 1)

    def reconstruction_error_l1(self, samples: list[list[float]], generated: list[int]) -> float:
        if not samples or not generated:
            return 1.0
        bins = max(generated) + 1
        h_true = [0.0] * bins
        h_gen = [0.0] * bins
        col0 = [row[0] for row in samples]
        lo, hi = min(col0), max(col0)
        scale = (hi - lo) if hi > lo else 1.0
        for v in col0:
            idx = min(bins - 1, max(0, int(((v - lo) / scale) * (bins - 1))))
            h_true[idx] += 1.0
        for g in generated:
            h_gen[min(bins - 1, max(0, g))] += 1.0
        st = sum(h_true) or 1.0
        sg = sum(h_gen) or 1.0
        return sum(abs((h_true[i] / st) - (h_gen[i] / sg)) for i in range(bins))

    def fidelity(self, samples: list[list[float]], generated: list[int]) -> float:
        return self.marginal_fidelity(samples, generated)

    def cross_column_dependency(self, samples: list[list[float]]) -> float:
        if not samples or len(samples[0]) < 2:
            return 0.0
        cols = len(samples[0])
        matrix = [[row[c] for row in samples] for c in range(cols)]
        score = 0.0
        pairs = 0
        for i in range(cols):
            for j in range(i + 1, cols):
                score += abs(self._pearson(matrix[i], matrix[j]))
                pairs += 1
        return 0.0 if pairs == 0 else score / pairs

    def marginal_fidelity(self, samples: list[list[float]], generated: list[int]) -> float:
        # 单列边缘分布 fidelity proxy
        err = self.reconstruction_error_l1(samples, generated)
        return max(0.0, 1.0 - min(1.0, err / 2.0))

    def joint_fidelity(self, samples: list[list[float]], generated: list[int], *, phys_dim: int) -> float:
        if not samples or len(samples[0]) < 2 or len(generated) < 2:
            return 0.0
        # 用(首列, 次列)联合分布与采样相邻对联合分布比较
        joint_true = [[1e-9] * phys_dim for _ in range(phys_dim)]
        c0 = [r[0] for r in samples]
        c1 = [r[1] for r in samples]
        lo0, hi0 = min(c0), max(c0)
        lo1, hi1 = min(c1), max(c1)
        s0 = (hi0 - lo0) if hi0 > lo0 else 1.0
        s1 = (hi1 - lo1) if hi1 > lo1 else 1.0
        for a, b in zip(c0, c1):
            i = min(phys_dim - 1, max(0, int(((a - lo0) / s0) * (phys_dim - 1))))
            j = min(phys_dim - 1, max(0, int(((b - lo1) / s1) * (phys_dim - 1))))
            joint_true[i][j] += 1.0

        joint_gen = [[1e-9] * phys_dim for _ in range(phys_dim)]
        for k in range(0, len(generated) - 1, 2):
            i = min(phys_dim - 1, max(0, generated[k]))
            j = min(phys_dim - 1, max(0, generated[k + 1]))
            joint_gen[i][j] += 1.0

        st = sum(sum(r) for r in joint_true)
        sg = sum(sum(r) for r in joint_gen)
        l1 = 0.0
        for i in range(phys_dim):
            for j in range(phys_dim):
                l1 += abs(joint_true[i][j] / st - joint_gen[i][j] / sg)
        return max(0.0, 1.0 - min(1.0, l1 / 2.0))

    def _pearson(self, x: list[float], y: list[float]) -> float:
        n = min(len(x), len(y))
        if n == 0:
            return 0.0
        mx = sum(x[:n]) / n
        my = sum(y[:n]) / n
        num = sum((x[i] - mx) * (y[i] - my) for i in range(n))
        denx = math.sqrt(sum((x[i] - mx) ** 2 for i in range(n)))
        deny = math.sqrt(sum((y[i] - my) ** 2 for i in range(n)))
        if denx == 0.0 or deny == 0.0:
            return 0.0
        return num / (denx * deny)


def q_error(estimate: float, truth: float) -> float:
    e = max(abs(estimate), 1e-12)
    t = max(abs(truth), 1e-12)
    return max(e / t, t / e)


def suggest_workload_config(
    samples: list[list[float]],
    *,
    max_num_sites: int = 32,
    max_phys_dim: int = 16,
    max_chi: int = 32,
) -> WorkloadConfig:
    if not samples:
        return WorkloadConfig()

    width = min(len(r) for r in samples)
    width = max(2, width)
    n = len(samples)

    # num_sites: 与特征维同阶，但受上限限制
    num_sites = max(4, min(max_num_sites, width))

    # phys_dim: 随样本规模缓慢增大，避免小数据过拟合
    phys_dim = max(4, min(max_phys_dim, int(2 + math.log2(max(4, n)))))

    # chi_max: 由有效复杂度决定（特征宽度 + 样本量）
    complexity = math.log2(max(4, n)) + math.log2(max(4, width))
    chi_max = max(4, min(max_chi, int(2 * complexity)))

    keep_ratio = 0.25 if width >= 8 else 0.5
    return WorkloadConfig(num_sites=num_sites, phys_dim=phys_dim, chi_max=chi_max, keep_ratio=keep_ratio)
