from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any

from data_plane.tn.cache import TNCache
from data_plane.tn.scoring import ScoreWeights, unified_score


@dataclass
class QueryCanonicalEntry:
    raw_query: str
    normalized_query: str
    fingerprint: str
    parser_version: str = "v1"
    created_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))


@dataclass
class TNPlanEntry:
    plan_id: str
    query_fingerprint: str
    tn_graph: dict[str, Any]
    rewrite_result: dict[str, Any]
    contraction_order: list[int]
    slicing_strategy: dict[str, Any]
    physical_layout_choice: dict[str, Any]
    execution_path: list[str]
    quality_annotation: dict[str, Any]
    score: float = 0.0
    score_breakdown: dict[str, float] = field(default_factory=dict)
    created_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))


@dataclass
class ArtifactEntry:
    artifact_type: str
    artifact_id: str
    plan_id: str
    payload: Any
    created_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))


class QueryCanonicalCache:
    __slots__ = ("_cache",)

    def __init__(self, capacity: int = 256) -> None:
        self._cache = TNCache(capacity=capacity)

    def normalize_query(self, query: str) -> str:
        return " ".join(query.strip().lower().split())

    def fingerprint(self, normalized_query: str, parser_version: str = "v1") -> str:
        digest = hashlib.sha256(f"{parser_version}:{normalized_query}".encode("utf-8")).hexdigest()
        return digest[:24]

    def put(self, query: str, *, parser_version: str = "v1") -> QueryCanonicalEntry:
        normalized = self.normalize_query(query)
        fp = self.fingerprint(normalized, parser_version=parser_version)
        entry = QueryCanonicalEntry(
            raw_query=query,
            normalized_query=normalized,
            fingerprint=fp,
            parser_version=parser_version,
        )
        self._cache.put(fp, entry)
        return entry

    def get(self, query: str, *, parser_version: str = "v1") -> QueryCanonicalEntry | None:
        normalized = self.normalize_query(query)
        fp = self.fingerprint(normalized, parser_version=parser_version)
        value = self._cache.get(fp)
        return value if isinstance(value, QueryCanonicalEntry) else None

    def get_by_fingerprint(self, fingerprint: str) -> QueryCanonicalEntry | None:
        value = self._cache.get(fingerprint)
        return value if isinstance(value, QueryCanonicalEntry) else None

    def snapshot(self) -> dict[str, Any]:
        return self._cache.snapshot()


class TNPlanCache:
    __slots__ = ("_cache",)

    def __init__(self, capacity: int = 256) -> None:
        self._cache = TNCache(capacity=capacity)

    def _plan_fingerprint(self, query_fingerprint: str, plan_payload: dict[str, Any]) -> str:
        canonical = json.dumps(plan_payload, sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(f"{query_fingerprint}:{canonical}".encode("utf-8")).hexdigest()
        return digest[:24]

    def put(
        self,
        *,
        query_fingerprint: str,
        tn_graph: dict[str, Any],
        rewrite_result: dict[str, Any],
        contraction_order: list[int],
        slicing_strategy: dict[str, Any],
        physical_layout_choice: dict[str, Any],
        execution_path: list[str],
        quality_annotation: dict[str, Any],
        weights: ScoreWeights | None = None,
    ) -> TNPlanEntry:
        score, breakdown = unified_score(
            query_utility=float(quality_annotation.get("query_utility", 0.0)),
            approximation_error=float(quality_annotation.get("approximation_error", 1.0)),
            reconstruction_cost=float(quality_annotation.get("reconstruction_cost", 1.0)),
            fidelity_loss=float(quality_annotation.get("fidelity_loss", 1.0)),
            materialization_latency=float(quality_annotation.get("materialization_latency", 1.0)),
            weights=weights,
        )
        payload = {
            "tn_graph": tn_graph,
            "rewrite_result": rewrite_result,
            "contraction_order": contraction_order,
            "slicing_strategy": slicing_strategy,
            "physical_layout_choice": physical_layout_choice,
            "execution_path": execution_path,
        }
        plan_id = self._plan_fingerprint(query_fingerprint, payload)
        entry = TNPlanEntry(
            plan_id=plan_id,
            query_fingerprint=query_fingerprint,
            tn_graph=tn_graph,
            rewrite_result=rewrite_result,
            contraction_order=list(contraction_order),
            slicing_strategy=dict(slicing_strategy),
            physical_layout_choice=dict(physical_layout_choice),
            execution_path=list(execution_path),
            quality_annotation=dict(quality_annotation),
            score=score,
            score_breakdown=breakdown,
        )
        self._cache.put(plan_id, entry)
        return entry

    def get(self, plan_id: str) -> TNPlanEntry | None:
        value = self._cache.get(plan_id)
        return value if isinstance(value, TNPlanEntry) else None

    def choose_best(self, plan_ids: list[str]) -> TNPlanEntry | None:
        best: TNPlanEntry | None = None
        for plan_id in plan_ids:
            entry = self.get(plan_id)
            if entry is None:
                continue
            if best is None or entry.score > best.score:
                best = entry
        return best

    def snapshot(self) -> dict[str, Any]:
        return self._cache.snapshot()


class MaterializedArtifactCache:
    __slots__ = ("_stores",)

    ARTIFACT_TYPES: tuple[str, ...] = (
        "tn_page",
        "decompressed_tensor_block",
        "boundary_tensor",
        "partial_contraction",
        "quantum_circuit_template",
        "calibrated_hardware_mapping",
        "measurement_result_cache",
        "compiled_qpanda_program",
        "execution_trace",
        "measurement_histogram",
    )

    def __init__(self, *, per_type_capacity: int = 128) -> None:
        self._stores: dict[str, TNCache] = {
            name: TNCache(capacity=per_type_capacity) for name in self.ARTIFACT_TYPES
        }

    def put(self, *, artifact_type: str, artifact_id: str, plan_id: str, payload: Any) -> ArtifactEntry:
        if artifact_type not in self._stores:
            raise ValueError(f"unsupported artifact type: {artifact_type}")
        entry = ArtifactEntry(
            artifact_type=artifact_type,
            artifact_id=artifact_id,
            plan_id=plan_id,
            payload=payload,
        )
        self._stores[artifact_type].put(artifact_id, entry)
        return entry

    def get(self, *, artifact_type: str, artifact_id: str) -> ArtifactEntry | None:
        if artifact_type not in self._stores:
            raise ValueError(f"unsupported artifact type: {artifact_type}")
        value = self._stores[artifact_type].get(artifact_id)
        return value if isinstance(value, ArtifactEntry) else None

    def snapshot(self) -> dict[str, Any]:
        return {name: store.snapshot() for name, store in self._stores.items()}


class TNMultiLayerCache:
    """三层缓存：query canonical / plan / materialized artifact。"""

    __slots__ = ("query", "plan", "artifact")

    def __init__(self) -> None:
        self.query = QueryCanonicalCache()
        self.plan = TNPlanCache()
        self.artifact = MaterializedArtifactCache()


    def execute(self, action: str, payload: Any, metadata: dict[str, Any] | None = None) -> Any:
        data = payload if isinstance(payload, dict) else {}
        if action == "query.put":
            return self.query.put(str(data.get("query", "")), parser_version=str(data.get("parser_version", "v1")))
        if action == "query.get":
            return self.query.get(str(data.get("query", "")), parser_version=str(data.get("parser_version", "v1")))
        if action == "plan.put":
            return self.plan.put(
                query_fingerprint=str(data.get("query_fingerprint", "")),
                tn_graph=dict(data.get("tn_graph", {})),
                rewrite_result=dict(data.get("rewrite_result", {})),
                contraction_order=list(data.get("contraction_order", [])),
                slicing_strategy=dict(data.get("slicing_strategy", {})),
                physical_layout_choice=dict(data.get("physical_layout_choice", {})),
                execution_path=list(data.get("execution_path", [])),
                quality_annotation=dict(data.get("quality_annotation", {})),
            )
        if action == "plan.get":
            return self.plan.get(str(data.get("plan_id", "")))
        if action == "artifact.put":
            return self.artifact.put(
                artifact_type=str(data.get("artifact_type", "")),
                artifact_id=str(data.get("artifact_id", "")),
                plan_id=str(data.get("plan_id", "")),
                payload=data.get("payload"),
            )
        if action == "artifact.get":
            return self.artifact.get(
                artifact_type=str(data.get("artifact_type", "")),
                artifact_id=str(data.get("artifact_id", "")),
            )
        if action == "summary":
            return self.summary()
        raise ValueError(f"unsupported multi-cache action: {action}")

    def summary(self) -> dict[str, Any]:
        return {
            "query": self.query.snapshot(),
            "plan": self.plan.snapshot(),
            "artifact": self.artifact.snapshot(),
        }
