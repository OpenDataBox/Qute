from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from data_plane.tn.workloads import TNWorkloadService, WorkloadConfig, q_error
from control_plane.semantic.normalizer import SemanticIR


@dataclass
class SemanticExperimentConfig:
    data_dir: Path
    limit: int = 512
    allow_synthetic_fallback: bool = False


class TNSemanticOrchestrator:
    __slots__ = ("service", "config")

    def __init__(self, *, service: TNWorkloadService, config: SemanticExperimentConfig) -> None:
        self.service = service
        self.config = config

    def apply_ir(self, ir: SemanticIR) -> None:
        self.service = TNWorkloadService(
            config=WorkloadConfig(
                num_sites=self.service.config.num_sites,
                phys_dim=self.service.config.phys_dim,
                chi_max=self.service.config.chi_max,
                keep_ratio=self.service.config.keep_ratio,
                requested_alu=ir.requested_alu,
                allow_auto_fallback=ir.allow_auto_fallback,
                structure_prior=ir.structure_prior,
            )
        )

    def run_dataset(
        self,
        dataset: str,
        samples: list[list[float]],
        files: list[str],
        source: str,
        *,
        ir: SemanticIR | None = None,
    ) -> dict[str, Any]:
        if ir is not None:
            self.apply_ir(ir)

        page = self.service.create_page(dataset=dataset, samples=samples)
        bonds = list(page.metadata.bond_dims)
        chi = max(1, self.service.config.chi_max)

        candidate_scores = {
            "dense_linear": max(0.05, min(0.95, (len(samples[0]) if samples else 1) / max(4.0, self.service.config.num_sites))),
            "mps_chain": max(0.05, min(0.99, 0.35 + (sum(bonds) / max(1.0, float(len(bonds) * chi))) * 0.5)),
            "tree_tn": max(0.05, min(0.90, 0.25 + (len(set(bonds)) / max(1.0, float(len(bonds)))) * 0.45)),
        }
        chosen_alu = max(candidate_scores, key=candidate_scores.get)
        process_log.append(
            {
                "stage": "alu_selection",
                "chosen_alu": chosen_alu,
                "candidate_scores": candidate_scores,
                "selection_reason": "mps_chain scored highest under bond-utilization and feature-width heuristics"
                if chosen_alu == "mps_chain"
                else f"{chosen_alu} scored highest under heuristic hardware fit",
            }
        )

        sampled = self.service.distribution_sampling(page, num_samples=64)
        agg = self.service.approximate_aggregate(samples)
        pred = lambda x: sum(x[: min(3, len(x))]) > 0
        sel = self.service.multi_attribute_selectivity(samples, pred)
        like = self.service.likelihood_estimation(page, samples[0])
        sim = self.service.similarity(samples[0], samples[min(1, len(samples) - 1)])

        compression = self.service.compression_ratio(page, samples)
        recon = self.service.reconstruction_error_l1(samples, sampled)
        fidelity = self.service.fidelity(samples, sampled)
        marginal_fidelity = self.service.marginal_fidelity(samples, sampled)
        joint_fidelity = self.service.joint_fidelity(samples, sampled, phys_dim=self.service.config.phys_dim)
        cross_col = self.service.cross_column_dependency(samples)
        hit = sum(1 for b in bonds if b >= chi)
        util_mean = (sum(b / chi for b in bonds) / len(bonds)) if bonds else 0.0

        num_atoms = max(1, self.service.config.num_sites)
        num_2q_gates = int(sum(max(1, b) for b in bonds))
        num_1q_gates = int(num_atoms * self.service.config.phys_dim)
        num_k_body_ops = int(max(1, len(set(bonds))) * max(1, num_atoms // 4))
        depth_estimate = int(max(1, len(bonds)) + max(1, chi // 2))
        parallel_layers = int(max(1, min(num_atoms, max(1, num_2q_gates // max(1, len(bonds) or 1)))))
        process_log.append(
            {
                "stage": "resource_estimate",
                "num_atoms": num_atoms,
                "num_1q_gates": num_1q_gates,
                "num_2q_gates": num_2q_gates,
                "num_k_body_ops": num_k_body_ops,
                "depth_estimate": depth_estimate,
                "parallel_layers": parallel_layers,
            }
        )

        return {
            "dataset": dataset,
            "source": source,
            "files": files,
            "input": {
                "samples": len(samples),
                "feature_width": len(samples[0]) if samples else 0,
                "num_sites": self.service.config.num_sites,
                "phys_dim": self.service.config.phys_dim,
                "chi_max": self.service.config.chi_max,
                "requested_alu": self.service.config.requested_alu,
                "allow_auto_fallback": self.service.config.allow_auto_fallback,
                "structure_prior": self.service.config.structure_prior,
            },
            "tn_page": page.summary(),
            "metrics": {
                "compression_ratio": compression,
                "fidelity": fidelity,
                "marginal_fidelity": marginal_fidelity,
                "joint_fidelity": joint_fidelity,
                "cross_column_dependency": cross_col,
                "reconstruction_error_l1": recon,
                "q_error_mean": q_error(agg["estimated_mean"], agg["ground_truth_mean"]),
                "q_error_var": q_error(agg["estimated_var"], agg["ground_truth_var"]),
                "q_error_selectivity": q_error(sel["estimated"], sel["ground_truth"]),
                "bond_dimension_variation": len(set(page.metadata.bond_dims)),
                "bond_hit_chi_max_count": hit,
                "bond_hit_chi_max_ratio": (hit / len(bonds)) if bonds else 0.0,
                "bond_utilization_mean": util_mean,
            },
            "workload": {
                "distribution_sampling": sampled,
                "approximate_aggregate": agg,
                "likelihood_estimation": like,
                "multi_attribute_selectivity": sel,
                "sampling": sampled[:16],
                "similarity": sim,
            },
            "alu_selection": {
                "chosen_alu": chosen_alu,
                "candidate_scores": candidate_scores,
                "selection_reason": process_log[0]["selection_reason"],
            },
            "resource_estimate": {
                "num_atoms": num_atoms,
                "num_1q_gates": num_1q_gates,
                "num_2q_gates": num_2q_gates,
                "num_k_body_ops": num_k_body_ops,
                "depth_estimate": depth_estimate,
                "parallel_layers": parallel_layers,
            },
            "theoretical_advantage_assessment": {
                "data_loading_reusability_score": round(min(1.0, 0.3 + util_mean * 0.7), 4),
                "classical_tn_baseline_risk": round(max(0.0, 1.0 - util_mean), 4),
                "advantage_likelihood": "high" if util_mean >= 0.75 else "medium" if util_mean >= 0.45 else "low",
                "assumption_flags": [
                    "requires strong symmetry" if len(set(bonds)) <= 2 else "sensitive to bond-dimension heterogeneity",
                    "benefit assumes stable feature ordering",
                ],
            },
            "process_log": process_log,
        }
