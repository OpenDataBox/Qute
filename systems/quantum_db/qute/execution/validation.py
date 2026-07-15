from __future__ import annotations

from typing import Any

from qute.api.contracts import QualityContract


def relative_error(estimate: Any, exact: Any) -> float | None:
    if not isinstance(estimate, (int, float)) or not isinstance(exact, (int, float)):
        return None
    return abs(float(estimate) - float(exact)) / max(1e-12, abs(float(exact)))


def validate_result(estimate: Any, exact: Any, quality: QualityContract) -> tuple[bool, list[str], float | None]:
    ok, reasons = quality.satisfied()
    error = relative_error(estimate, exact)
    if error is not None:
        quality.estimated_error = error
        if error > quality.error_budget:
            reasons.append("observed result error exceeds budget")
            ok = False
    return ok, reasons, error
