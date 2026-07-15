from __future__ import annotations

from collections import defaultdict
from typing import Any

from qute.api.query_request import QueryRequest


def filtered_rows(request: QueryRequest) -> list[dict[str, Any]]:
    return [row for row in request.rows if all(_matches(row.get(f["column"]), str(f.get("op", "=")), f.get("value")) for f in request.filters)]


def execute_classical(request: QueryRequest) -> Any:
    rows = filtered_rows(request)
    agg = str(request.aggregate.get("type", "count")).lower()
    column = request.aggregate.get("column")
    if request.group_by:
        grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            grouped[tuple(row.get(key) for key in request.group_by)].append(row)
        return {"|".join(map(str, key)): _aggregate(values, agg, column) for key, values in grouped.items()}
    return _aggregate(rows, agg, column)


def _aggregate(rows: list[dict[str, Any]], agg: str, column: str | None) -> Any:
    if agg in {"count", "qestimate"} and not column:
        return len(rows)
    values = [float(row[column]) for row in rows if column in row and row[column] is not None] if column else []
    if agg in {"sum", "qestimate"}: return sum(values)
    if agg in {"mean", "avg", "qexpect"}: return sum(values) / len(values) if values else 0.0
    if agg == "min": return min(values) if values else None
    if agg == "max": return max(values) if values else None
    if agg == "count": return len(rows)
    raise ValueError(f"unsupported classical aggregate: {agg}")


def _matches(actual: Any, op: str, expected: Any) -> bool:
    if op == "=": return actual == expected
    if op in {"!=", "<>"}: return actual != expected
    if op == "between": return actual is not None and expected[0] <= actual <= expected[1]
    if op == "in": return actual in expected
    if op == "<": return actual is not None and actual < expected
    if op == "<=": return actual is not None and actual <= expected
    if op == ">": return actual is not None and actual > expected
    if op == ">=": return actual is not None and actual >= expected
    raise ValueError(f"unsupported filter operator: {op}")
