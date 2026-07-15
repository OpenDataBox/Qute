from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

_HINT = re.compile(r"/\*\+\s*QDB_(AUTO|QUANTUM|TN|HYBRID|CLASSICAL|SYNC)(?:\(timeout_ms=(\d+)\))?\s*\*/", re.I)
_FROM = re.compile(r"\bFROM\s+((?:\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*)(?:\s*\.\s*(?:\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*))?)", re.I)
_WHERE = re.compile(r"\bWHERE\b(?P<body>.*?)(?=\b(?:GROUP\s+BY|ORDER\s+BY|LIMIT|OFFSET|HAVING|UNION|INTERSECT|EXCEPT|FOR)\b|;|$)", re.I | re.S)
_PREDICATE = re.compile(
    r"^\s*(?P<column>(?:\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*)(?:\s*\.\s*(?:\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*))?)\s*"
    r"(?P<operator>=|<>|!=|<=|>=|<|>)\s*(?P<value>'(?:[^']|'')*'|[-+]?\d+(?:\.\d+)?|TRUE|FALSE|NULL)\s*$",
    re.I,
)


@dataclass(slots=True)
class Predicate:
    column: str
    operator: str
    value: Any
    scalar_type: str = ""


@dataclass(slots=True)
class RelationalIR:
    query_id: str
    sql: str
    relation: str
    snapshot_version: str
    predicates: list[Predicate] = field(default_factory=list)
    joins: list[str] = field(default_factory=list)
    aggregates: list[str] = field(default_factory=list)
    hint: str = "auto"
    timeout_ms: int | None = None
    estimated_rows: int | None = None
    estimated_selectivity: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_hint(sql: str) -> tuple[str, int | None]:
    hint, timeout = "auto", None
    for match in _HINT.finditer(sql):
        name = match.group(1).lower()
        if name == "sync":
            timeout = int(match.group(2) or 30_000)
        else:
            hint = name
    return hint, timeout


def build_relational_ir(params: dict[str, Any]) -> RelationalIR:
    sql = str(params.get("sql", "")).strip()
    if not sql:
        raise ValueError("sql is required")
    hint, parsed_timeout = parse_hint(sql)
    supplied_predicates = params.get("predicates", [])
    if not isinstance(supplied_predicates, list):
        raise ValueError("predicates must be an array")
    predicates = [Predicate(str(p["column"]), str(p.get("operator", "=")), p.get("value"), str(p.get("scalar_type", ""))) for p in supplied_predicates]
    inferred_relation, inferred_predicates, joins, aggregates = _infer_sql_shape(sql)
    if not predicates:
        predicates = inferred_predicates
    return RelationalIR(
        query_id=str(params.get("query_id", "")), sql=sql,
        relation=str(params.get("relation", inferred_relation)), snapshot_version=str(params.get("snapshot_version", "")),
        predicates=predicates, joins=[str(v) for v in params.get("joins", joins)],
        aggregates=[str(v) for v in params.get("aggregates", aggregates)],
        hint=str(params.get("hint", hint)).lower(), timeout_ms=params.get("timeout_ms", parsed_timeout),
        estimated_rows=_optional_int(params.get("estimated_rows")),
        estimated_selectivity=_optional_float(params.get("estimated_selectivity")),
    )


def _optional_int(value: Any) -> int | None:
    return None if value is None else int(value)


def _optional_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _infer_sql_shape(sql: str) -> tuple[str, list[Predicate], list[str], list[str]]:
    """Extract only the simple conjunctive subset that can safely be advisory.

    PostgreSQL remains the parser and the final authority.  This deliberately ignores
    unsupported expressions (OR, functions, subqueries, casts, and non-literal values)
    instead of guessing a candidate set that could be unsound.
    """
    from_match = _FROM.search(sql)
    relation = _normalise_identifier(from_match.group(1)) if from_match else ""
    predicates: list[Predicate] = []
    where_match = _WHERE.search(sql)
    if where_match:
        body = where_match.group("body")
        if not re.search(r"\bOR\b", body, re.I):
            for term in _split_and(body):
                match = _PREDICATE.match(term)
                if match is None:
                    predicates = []
                    break
                predicates.append(Predicate(
                    _normalise_identifier(match.group("column")).rsplit(".", 1)[-1],
                    match.group("operator"),
                    _parse_literal(match.group("value")),
                ))
    upper = sql.upper()
    joins = ["join"] if re.search(r"\bJOIN\b", upper) else []
    aggregates = []
    if re.search(r"\bCOUNT\s*\(", upper):
        aggregates.append("count")
    if re.search(r"\bGROUP\s+BY\b", upper):
        aggregates.append("group_by")
    return relation, predicates, joins, aggregates


def _split_and(body: str) -> list[str]:
    """Split a WHERE clause on unquoted AND tokens for the supported SQL subset."""
    pieces: list[str] = []
    start = 0
    quoted = False
    index = 0
    while index < len(body):
        if body[index] == "'":
            if quoted and index + 1 < len(body) and body[index + 1] == "'":
                index += 2
                continue
            quoted = not quoted
            index += 1
            continue
        if not quoted and body[index:index + 3].upper() == "AND":
            before = body[index - 1] if index else " "
            after = body[index + 3] if index + 3 < len(body) else " "
            if not (before.isalnum() or before in "_$") and not (after.isalnum() or after in "_$"):
                pieces.append(body[start:index])
                start = index + 3
                index += 3
                continue
        index += 1
    pieces.append(body[start:])
    return pieces


def _normalise_identifier(value: str) -> str:
    return ".".join(part.strip().strip('"').replace('""', '"') for part in value.split("."))


def _parse_literal(value: str) -> Any:
    upper = value.upper()
    if upper == "NULL":
        return None
    if upper == "TRUE":
        return True
    if upper == "FALSE":
        return False
    if value.startswith("'"):
        return value[1:-1].replace("''", "'")
    return float(value) if "." in value else int(value)
