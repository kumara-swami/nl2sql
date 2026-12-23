from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


VALID_LOGICAL_OPERATORS = frozenset({"AND", "OR", "NOT"})
VALID_CONDITION_OPERATORS = frozenset({
    "=",
    "!=",
    "<>",
    ">",
    "<",
    ">=",
    "<=",
    "BETWEEN",
    "NOT BETWEEN",
    "IN",
    "NOT IN",
    "LIKE",
    "NOT LIKE",
    "IS NULL",
    "IS NOT NULL",
})
VALID_AGG_FUNCTIONS = frozenset({"COUNT", "SUM", "AVG", "MIN", "MAX"})
VALID_DIRECTIONS = frozenset({"ASC", "DESC"})


@dataclass
class SubquerySpec:
    """Structured representation of a safe nested subquery or CTE pattern."""

    pattern: str  # "in_subquery" | "exists" | "not_exists" | "aggregate_scalar" | "cte"
    outer_table: str = ""
    outer_column: str = ""
    inner_table: str = ""
    inner_column: str = ""
    inner_agg: str | None = None
    comparator: str | None = None
    cte_name: str | None = None
    join_column: str | None = None
    inner_conditions: list[dict[str, Any]] = field(default_factory=list)
    provenance: str = "inferred"
    supported: bool = True
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ConditionLeaf:
    """Single atomic predicate in the structured WHERE/HAVING filter tree."""

    column: str
    operator: str
    table: str = ""
    value: Any = None
    value_end: Any = None
    values: list[Any] = field(default_factory=list)
    data_type: str = "unknown"
    negated: bool = False
    provenance: str = "explicit"  # "explicit" | "inferred"
    confidence: float = 1.0
    evidence: str = ""
    subquery: SubquerySpec | None = None

    def to_dict(self) -> dict[str, Any]:
        data = {
            "column": self.column,
            "operator": self.operator,
        }
        if self.table:
            data["table"] = self.table
        if self.operator in {"BETWEEN", "NOT BETWEEN"}:
            data["value"] = self.value
            data["value_end"] = self.value_end
        elif self.operator in {"IN", "NOT IN"}:
            if self.subquery is not None:
                data["subquery"] = self.subquery.to_dict()
            else:
                data["values"] = list(self.values)
        elif self.operator in {"IS NULL", "IS NOT NULL"}:
            pass
        else:
            data["value"] = self.value
            if self.subquery is not None:
                data["subquery"] = self.subquery.to_dict()
        data["data_type"] = self.data_type
        if self.negated:
            data["negated"] = True
        data["provenance"] = self.provenance
        data["confidence"] = self.confidence
        if self.evidence:
            data["evidence"] = self.evidence
        return data


@dataclass
class LogicalGroup:
    """Boolean connective node grouping ConditionLeaf or nested LogicalGroup nodes."""

    logical_operator: str = "AND"  # "AND" | "OR" | "NOT"
    conditions: list[ConditionLeaf | LogicalGroup] = field(default_factory=list)
    provenance: str = "explicit"

    def to_dict(self) -> dict[str, Any]:
        return {
            "logical_operator": self.logical_operator,
            "conditions": [
                c.to_dict() if hasattr(c, "to_dict") else c
                for c in self.conditions
            ],
            "provenance": self.provenance,
        }


@dataclass
class ProjectionItem:
    table: str
    column: str
    alias: str | None = None
    expression_type: str = "column"  # "column" | "aggregate"
    provenance: str = "explicit"
    confidence: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AggregationSpec:
    function: str  # COUNT, SUM, AVG, MIN, MAX
    table: str
    column: str  # physical column or "*"
    alias: str | None = None
    distinct: bool = False
    provenance: str = "explicit"
    confidence: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HavingCondition:
    function: str
    table: str
    column: str
    operator: str
    value: Any
    value_end: Any = None
    provenance: str = "explicit"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class OrderingSpec:
    table: str
    column: str
    direction: str = "ASC"
    priority: int = 1
    aggregate_function: str | None = None
    provenance: str = "explicit"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LimitSpec:
    limit: int | None = None
    offset: int | None = None
    is_top_n: bool = False
    tie_ambiguous: bool = False
    provenance: str = "explicit"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DateFilterSpec:
    table: str
    column: str
    kind: str  # "exact" | "range" | "before" | "after" | "month" | "year" | "relative" | "invalid"
    start_date: str | None = None
    end_date: str | None = None
    month: int | None = None
    year: int | None = None
    raw_text: str = ""
    timezone_defined: bool = False
    reference_date: str | None = None
    invalid_reason: str | None = None
    provenance: str = "explicit"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FieldConfidence:
    field_name: str
    status: str  # "resolved" | "inferred" | "ambiguous" | "unresolved"
    chosen: Any = None
    candidates: list[Any] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    provenance: str = "explicit"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class QueryIR:
    """
    Dataset-agnostic structured intermediate representation (IR) capturing user intent,
    schema-linked targets, logical filter AST, aggregations, grouping, ranking, dates,
    subqueries, and ambiguity/clarification state before SQL generation.
    """

    original_question: str
    normalized_question: str
    primary_intent: str = "lookup"
    intents: list[str] = field(default_factory=lambda: ["lookup"])
    workspace_id: str = "default"
    complexity: str = "simple"
    requires_clarification: bool = False
    clarification_type: str | None = None
    clarification_reasons: list[str] = field(default_factory=list)

    required_tables: list[str] = field(default_factory=list)
    table_aliases: dict[str, str] = field(default_factory=dict)
    intermediate_tables: list[str] = field(default_factory=list)
    approved_paths: list[dict[str, Any]] = field(default_factory=list)
    join_predicates: list[dict[str, Any]] = field(default_factory=list)

    projection: list[ProjectionItem] = field(default_factory=list)
    distinct: bool = False
    projection_explicit: bool = False

    where: LogicalGroup | None = None
    date_filters: list[DateFilterSpec] = field(default_factory=list)
    temporal_grouping: str | None = None

    aggregations: list[AggregationSpec] = field(default_factory=list)
    group_by: list[ProjectionItem] = field(default_factory=list)
    having: list[HavingCondition] = field(default_factory=list)
    multi_table_aggregation_risk: bool = False

    order_by: list[OrderingSpec] = field(default_factory=list)
    limit: LimitSpec | None = None
    subqueries: list[SubquerySpec] = field(default_factory=list)

    field_confidence: list[FieldConfidence] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "metadata": {
                "original_question": self.original_question,
                "normalized_question": self.normalized_question,
                "primary_intent": self.primary_intent,
                "intents": list(self.intents),
                "workspace_id": self.workspace_id,
                "complexity": self.complexity,
                "requires_clarification": self.requires_clarification,
                "clarification_type": self.clarification_type,
                "clarification_reasons": list(self.clarification_reasons),
            },
            "tables": {
                "required_tables": list(self.required_tables),
                "table_aliases": dict(self.table_aliases),
                "intermediate_tables": list(self.intermediate_tables),
                "approved_paths": list(self.approved_paths),
                "join_predicates": list(self.join_predicates),
            },
            "projection": {
                "items": [p.to_dict() for p in self.projection],
                "distinct": self.distinct,
                "explicit": self.projection_explicit,
            },
            "conditions": self.where.to_dict() if self.where is not None else None,
            "date_expressions": {
                "filters": [d.to_dict() for d in self.date_filters],
                "temporal_grouping": self.temporal_grouping,
            },
            "aggregation": {
                "items": [a.to_dict() for a in self.aggregations],
                "multi_table_risk": self.multi_table_aggregation_risk,
            },
            "grouping": {
                "group_by": [g.to_dict() for g in self.group_by],
                "having": [h.to_dict() for h in self.having],
            },
            "ordering": [o.to_dict() for o in self.order_by],
            "limiting": self.limit.to_dict() if self.limit is not None else None,
            "subqueries": [s.to_dict() for s in self.subqueries],
            "confidence": [fc.to_dict() for fc in self.field_confidence],
            "warnings": list(self.warnings),
        }

    @classmethod
    def _parse_condition_node(cls, raw: dict[str, Any]) -> ConditionLeaf | LogicalGroup:
        if "logical_operator" in raw:
            return LogicalGroup(
                logical_operator=str(raw["logical_operator"]).upper(),
                conditions=[
                    cls._parse_condition_node(c)
                    for c in (raw.get("conditions") or [])
                    if isinstance(c, dict)
                ],
                provenance=str(raw.get("provenance", "explicit")),
            )
        sub_raw = raw.get("subquery")
        sub = SubquerySpec(**sub_raw) if isinstance(sub_raw, dict) else None
        return ConditionLeaf(
            column=str(raw.get("column", "")),
            operator=str(raw.get("operator", "=")),
            table=str(raw.get("table", "")),
            value=raw.get("value"),
            value_end=raw.get("value_end"),
            values=list(raw.get("values") or []),
            data_type=str(raw.get("data_type", "unknown")),
            negated=bool(raw.get("negated", False)),
            provenance=str(raw.get("provenance", "explicit")),
            confidence=float(raw.get("confidence", 1.0)),
            evidence=str(raw.get("evidence", "")),
            subquery=sub,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QueryIR:
        meta = data.get("metadata") or {}
        tbls = data.get("tables") or {}
        proj = data.get("projection") or {}
        dates = data.get("date_expressions") or {}
        agg = data.get("aggregation") or {}
        grp = data.get("grouping") or {}
        lim = data.get("limiting")
        cond_raw = data.get("conditions")

        where_node = None
        if isinstance(cond_raw, dict):
            parsed = cls._parse_condition_node(cond_raw)
            if isinstance(parsed, LogicalGroup):
                where_node = parsed
            else:
                where_node = LogicalGroup(logical_operator="AND", conditions=[parsed])

        return cls(
            original_question=str(meta.get("original_question", "")),
            normalized_question=str(meta.get("normalized_question", "")),
            primary_intent=str(meta.get("primary_intent", "lookup")),
            intents=list(meta.get("intents") or ["lookup"]),
            workspace_id=str(meta.get("workspace_id", "default")),
            complexity=str(meta.get("complexity", "simple")),
            requires_clarification=bool(meta.get("requires_clarification", False)),
            clarification_type=meta.get("clarification_type"),
            clarification_reasons=list(meta.get("clarification_reasons") or []),
            required_tables=list(tbls.get("required_tables") or []),
            table_aliases=dict(tbls.get("table_aliases") or {}),
            intermediate_tables=list(tbls.get("intermediate_tables") or []),
            approved_paths=list(tbls.get("approved_paths") or []),
            join_predicates=list(tbls.get("join_predicates") or []),
            projection=[
                ProjectionItem(**item) for item in (proj.get("items") or []) if isinstance(item, dict)
            ],
            distinct=bool(proj.get("distinct", False)),
            projection_explicit=bool(proj.get("explicit", False)),
            where=where_node,
            date_filters=[
                DateFilterSpec(**d) for d in (dates.get("filters") or []) if isinstance(d, dict)
            ],
            temporal_grouping=dates.get("temporal_grouping"),
            aggregations=[
                AggregationSpec(**a) for a in (agg.get("items") or []) if isinstance(a, dict)
            ],
            multi_table_aggregation_risk=bool(agg.get("multi_table_risk", False)),
            group_by=[
                ProjectionItem(**g) for g in (grp.get("group_by") or []) if isinstance(g, dict)
            ],
            having=[
                HavingCondition(**h) for h in (grp.get("having") or []) if isinstance(h, dict)
            ],
            order_by=[
                OrderingSpec(**o) for o in (data.get("ordering") or []) if isinstance(o, dict)
            ],
            limit=LimitSpec(**lim) if isinstance(lim, dict) else None,
            subqueries=[
                SubquerySpec(**s) for s in (data.get("subqueries") or []) if isinstance(s, dict)
            ],
            field_confidence=[
                FieldConfidence(**fc) for fc in (data.get("confidence") or []) if isinstance(fc, dict)
            ],
            warnings=list(data.get("warnings") or []),
        )


def _canonical_condition_tree(node: ConditionLeaf | LogicalGroup | dict[str, Any] | None) -> Any:
    if node is None:
        return None
    d = node.to_dict() if hasattr(node, "to_dict") else dict(node)
    if "logical_operator" in d:
        op = str(d.get("logical_operator") or "AND").upper()
        children = [_canonical_condition_tree(c) for c in (d.get("conditions") or []) if c is not None]
        children = [c for c in children if c is not None]
        if not children:
            return None
        if len(children) == 1 and op in {"AND", "OR"}:
            return children[0]
        if op in {"AND", "OR"}:
            import json as _json
            children = sorted(children, key=lambda item: _json.dumps(item, sort_keys=True, ensure_ascii=False))
        return {"logical_operator": op, "conditions": children}

    val = d.get("value")
    val_end = d.get("value_end")
    vals = [str(v).strip().casefold() if isinstance(v, str) else v for v in (d.get("values") or [])]
    if str(d.get("operator") or "").upper() in {"IN", "NOT IN"}:
        vals = sorted(vals, key=lambda x: str(x))
    return {
        "table": str(d.get("table") or "").casefold(),
        "column": str(d.get("column") or "").casefold(),
        "operator": str(d.get("operator") or "=").upper(),
        "value": str(val).strip().casefold() if isinstance(val, str) else val,
        "value_end": str(val_end).strip().casefold() if isinstance(val_end, str) else val_end,
        "values": vals,
        "negated": bool(d.get("negated", False)),
    }


def canonical_query_ir_signature(ir: QueryIR | dict[str, Any]) -> dict[str, Any]:
    """
    Produce a language-independent structural signature of a QueryIR,
    ignoring non-semantic metadata (original wording, source language,
    confidence scores, provenance tags, timestamps, message IDs, warnings).
    """
    obj = ir if isinstance(ir, QueryIR) else QueryIR.from_dict(ir)
    return {
        "required_tables": sorted(t.casefold() for t in obj.required_tables),
        "intermediate_tables": sorted(t.casefold() for t in obj.intermediate_tables),
        "approved_paths": sorted(
            (
                str(p.get("left_table", "")).casefold(),
                str(p.get("left_column", "")).casefold(),
                str(p.get("right_table", "")).casefold(),
                str(p.get("right_column", "")).casefold(),
            )
            for p in (obj.approved_paths or [])
            if isinstance(p, dict)
        ),
        "join_predicates": sorted(
            str(p.get("on", "")).casefold()
            for p in (obj.join_predicates or [])
            if isinstance(p, dict) and p.get("on")
        ),
        "projection": sorted(
            (p.table.casefold(), p.column.casefold(), p.expression_type)
            for p in obj.projection
            if p.column
        ),
        "distinct": bool(obj.distinct),
        "where": _canonical_condition_tree(obj.where),
        "date_filters": sorted(
            (
                df.table.casefold(),
                df.column.casefold(),
                df.kind,
                df.start_date,
                df.end_date,
                df.month,
                df.year,
            )
            for df in obj.date_filters
        ),
        "temporal_grouping": obj.temporal_grouping,
        "aggregations": sorted(
            (a.function.upper(), a.table.casefold(), a.column.casefold(), bool(a.distinct))
            for a in obj.aggregations
        ),
        "group_by": sorted(
            (g.table.casefold(), g.column.casefold())
            for g in obj.group_by
            if g.column
        ),
        "having": sorted(
            (
                h.function.upper(),
                h.table.casefold(),
                h.column.casefold(),
                str(h.operator or "").upper(),
                str(h.value).strip().casefold() if isinstance(h.value, str) else h.value,
                h.value_end,
            )
            for h in obj.having
        ),
        "order_by": [
            (
                o.table.casefold(),
                o.column.casefold(),
                o.direction.upper(),
                o.aggregate_function.upper() if o.aggregate_function else None,
                int(o.priority),
            )
            for o in sorted(obj.order_by, key=lambda x: x.priority)
        ],
        "limit": (
            (obj.limit.limit, obj.limit.offset, bool(obj.limit.is_top_n))
            if obj.limit is not None
            else None
        ),
        "subqueries": sorted(
            (
                s.pattern,
                s.outer_table.casefold(),
                s.outer_column.casefold(),
                s.inner_table.casefold(),
                s.inner_column.casefold(),
                s.inner_agg.upper() if s.inner_agg else None,
                s.comparator,
            )
            for s in obj.subqueries
        ),
    }


def are_query_irs_equivalent(
    left: QueryIR | dict[str, Any],
    right: QueryIR | dict[str, Any],
) -> dict[str, Any]:
    """
    Compare two QueryIR objects structurally across semantic dimensions,
    reporting exact field-level differences when non-equivalent.
    """
    sig_l = canonical_query_ir_signature(left)
    sig_r = canonical_query_ir_signature(right)
    diffs = [
        key
        for key in sig_l
        if sig_l.get(key) != sig_r.get(key)
    ]
    return {
        "equivalent": len(diffs) == 0,
        "differences": diffs,
        "left_signature": sig_l,
        "right_signature": sig_r,
    }
