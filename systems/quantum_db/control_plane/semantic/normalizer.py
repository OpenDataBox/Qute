from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(slots=True)
class SemanticIR:
    requested_alu: str | None = None
    allow_auto_fallback: bool = True
    structure_prior: str | None = None
    warnings: list[str] = field(default_factory=list)


def normalize_to_ir(params: Mapping[str, Any], *, sample_rows: list[list[float]] | None = None) -> SemanticIR:
    requested_alu = _to_optional_str(params.get("requested_alu"))
    allow_auto_fallback = _to_bool(params.get("allow_auto_fallback"), default=True)
    structure_prior = _normalize_structure_prior(params.get("structure_prior"))

    if structure_prior is None:
        structure_prior = _infer_structure_from_alu(requested_alu)

    warnings: list[str] = []
    if requested_alu == "wsym" and not _is_exchange_symmetric(sample_rows or []):
        warnings.append("requested_alu=wsym 需要交换对称数据，但当前样本不满足交换对称性。")

    return SemanticIR(
        requested_alu=requested_alu,
        allow_auto_fallback=allow_auto_fallback,
        structure_prior=structure_prior,
        warnings=warnings,
    )


def _to_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_bool(value: Any, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    lowered = str(value).strip().casefold()
    if lowered in {"1", "true", "yes", "y", "on"}:
        return True
    if lowered in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _normalize_structure_prior(value: Any) -> str | None:
    if value is None:
        return None
    lowered = str(value).strip().casefold()
    aliases = {
        "local": "local",
        "tree": "tree",
        "sym": "symmetry",
        "symmetric": "symmetry",
        "symmetry": "symmetry",
        "constraint": "constraint",
    }
    return aliases.get(lowered)


def _infer_structure_from_alu(alu: str | None) -> str | None:
    return {
        "wloc": "local",
        "wbrick": "local",
        "wtree": "tree",
        "wstar": "constraint",
        "wsym": "symmetry",
    }.get(alu)


def _is_exchange_symmetric(rows: list[list[float]]) -> bool:
    if not rows:
        return True
    if any(len(row) != len(rows[0]) for row in rows):
        return False
    width = len(rows[0])
    if width <= 1:
        return True

    col_means = [sum(row[i] for row in rows) / len(rows) for i in range(width)]
    baseline = sum(col_means) / width
    max_dev = max(abs(mean - baseline) for mean in col_means)
    return max_dev <= 1e-6
