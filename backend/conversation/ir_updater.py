from __future__ import annotations

import copy
import re
from typing import Any

import sqlglot
from sqlglot import exp

from conversation.dialogue_state import DialogueState, QueryIRPatchOp
from intelligence.intent_classifier import extract_number_word_or_digit
from intelligence.query_ir import (
    AggregationSpec,
    ConditionLeaf,
    HavingCondition,
    LimitSpec,
    LogicalGroup,
    OrderingSpec,
    ProjectionItem,
    QueryIR,
)
from intelligence.query_understanding import QueryUnderstandingEngine
from intelligence.semantic_linker import SemanticColumnLinker, tokenize_identifier
from language.multilingual_normalizer import MultilingualNormalizer


def _clone_ir(ir: QueryIR) -> QueryIR:
    return QueryIR.from_dict(ir.to_dict())


def _normalize_text(val: Any) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip()).casefold()


def _column_tokens(col_name: str) -> set[str]:
    return set(tokenize_identifier(col_name))


def _iter_leaves(node: LogicalGroup | ConditionLeaf | None) -> list[ConditionLeaf]:
    if node is None:
        return []
    if isinstance(node, ConditionLeaf):
        return [node]
    out: list[ConditionLeaf] = []
    for ch in node.conditions:
        out.extend(_iter_leaves(ch))
    return out


def _condition_signature(leaf: ConditionLeaf) -> tuple[str, str, str, Any, Any, tuple[Any, ...]]:
    return (
        leaf.table.casefold(),
        leaf.column.casefold(),
        leaf.operator.upper(),
        leaf.value if not isinstance(leaf.value, str) else leaf.value.casefold(),
        leaf.value_end if not isinstance(leaf.value_end, str) else leaf.value_end.casefold(),
        tuple(v.casefold() if isinstance(v, str) else v for v in leaf.values),
    )


def _prune_logical_group(node: LogicalGroup | ConditionLeaf | None) -> LogicalGroup | ConditionLeaf | None:
    if node is None:
        return None
    if isinstance(node, ConditionLeaf):
        return node
    cleaned: list[ConditionLeaf | LogicalGroup] = []
    for ch in node.conditions:
        sub = _prune_logical_group(ch)
        if sub is not None:
            cleaned.append(sub)
    if not cleaned:
        return None
    if len(cleaned) == 1 and node.logical_operator == "AND":
        return cleaned[0]
    return LogicalGroup(
        logical_operator=node.logical_operator,
        conditions=cleaned,
        provenance=node.provenance,
    )


def _wrap_as_root_and(node: LogicalGroup | ConditionLeaf | None) -> LogicalGroup | None:
    pruned = _prune_logical_group(node)
    if pruned is None:
        return None
    if isinstance(pruned, ConditionLeaf):
        return LogicalGroup(logical_operator="AND", conditions=[pruned], provenance=pruned.provenance)
    if pruned.logical_operator == "AND":
        return pruned
    return LogicalGroup(logical_operator="AND", conditions=[pruned], provenance=pruned.provenance)


def build_sql_where_from_ir_node(node: LogicalGroup | ConditionLeaf | None) -> exp.Expression | None:
    """Deterministically compile a QueryIR WHERE condition tree into a SQLGlot AST expression."""
    if node is None:
        return None
    if isinstance(node, LogicalGroup):
        children = [build_sql_where_from_ir_node(ch) for ch in node.conditions]
        children = [c for c in children if c is not None]
        if not children:
            return None
        if node.logical_operator == "NOT":
            return exp.Not(this=exp.Paren(this=children[0]))
        cur = children[0]
        if isinstance(cur, (exp.And, exp.Or)) and node.logical_operator == "AND" and isinstance(cur, exp.Or):
            cur = exp.Paren(this=cur)
        for ch in children[1:]:
            if node.logical_operator == "AND":
                if isinstance(ch, exp.Or):
                    ch = exp.Paren(this=ch)
                cur = exp.and_(cur, ch)
            else:
                if isinstance(ch, exp.And):
                    ch = exp.Paren(this=ch)
                cur = exp.or_(cur, ch)
        return cur

    tbl = node.table or None
    col_expr = exp.column(node.column, table=tbl, quoted=True)
    op = node.operator.upper()

    def _lit(val: Any) -> exp.Expression:
        if isinstance(val, bool):
            return exp.Literal.number(1 if val else 0)
        if isinstance(val, (int, float)):
            if float(val) < 0:
                return exp.Neg(this=exp.Literal.number(abs(val)))
            return exp.Literal.number(val)
        return exp.Literal.string(str(val))

    if op == "IS NULL":
        return exp.Is(this=col_expr, expression=exp.Null())
    if op == "IS NOT NULL":
        return exp.Not(this=exp.Is(this=col_expr, expression=exp.Null()))
    if op in {"BETWEEN", "NOT BETWEEN"}:
        b = exp.Between(this=col_expr, low=_lit(node.value), high=_lit(node.value_end))
        return exp.Not(this=b) if op == "NOT BETWEEN" else b
    if op in {"IN", "NOT IN"}:
        exprs = [_lit(v) for v in node.values]
        inn = exp.In(this=col_expr, expressions=exprs)
        return exp.Not(this=inn) if op == "NOT IN" else inn
    if op in {"LIKE", "NOT LIKE"}:
        lk = exp.Like(this=col_expr, expression=_lit(node.value))
        return exp.Not(this=lk) if op == "NOT LIKE" else lk
    rhs = _lit(node.value)
    op_map = {
        "=": exp.EQ,
        "!=": exp.NEQ,
        "<>": exp.NEQ,
        ">": exp.GT,
        ">=": exp.GTE,
        "<": exp.LT,
        "<=": exp.LTE,
    }
    cls = op_map.get(op, exp.EQ)
    return cls(this=col_expr, expression=rhs)


def apply_ir_clauses_to_sql_ast(
    sql: str,
    ir: QueryIR,
    schema: dict[str, Any] | None = None,
) -> str | None:
    """
    Use SQLGlot AST inspection & reconstruction (never regex string rewriting)
    to apply authoritative QueryIR WHERE, GROUP BY, HAVING, ORDER BY, LIMIT, and
    safe projection updates onto a valid single-SELECT SQLite query.
    """
    try:
        parsed = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return None
    if not isinstance(parsed, exp.Select):
        return None
    if parsed.args.get("with_") or parsed.find(exp.Union) is not None or parsed.find(exp.Subquery) is not None:
        return None

    # Validate table scope matches QueryIR required tables cleanly
    cte_names = {c.alias_or_name for c in parsed.find_all(exp.CTE) if getattr(c, "alias_or_name", None)}
    sql_tables = [t.name for t in parsed.find_all(exp.Table) if t.name and t.name not in cte_names]
    if not sql_tables:
        return None

    multi_table = len(sql_tables) > 1 or bool(parsed.args.get("joins"))

    def _fix_table(leaf_tbl: str) -> str:
        if leaf_tbl:
            return leaf_tbl if multi_table else ""
        return sql_tables[0] if multi_table else ""

    def _rebind_tables(node: LogicalGroup | ConditionLeaf | None) -> LogicalGroup | ConditionLeaf | None:
        if node is None:
            return None
        if isinstance(node, LogicalGroup):
            return LogicalGroup(
                logical_operator=node.logical_operator,
                conditions=[_rebind_tables(ch) for ch in node.conditions if ch is not None],
                provenance=node.provenance,
            )
        cloned = copy.deepcopy(node)
        cloned.table = _fix_table(cloned.table)
        return cloned

    # Apply WHERE from QueryIR
    if ir.where is not None and ir.where.conditions:
        where_expr = build_sql_where_from_ir_node(_rebind_tables(ir.where))
        if where_expr is not None:
            parsed.set("where", exp.Where(this=where_expr))
    else:
        parsed.set("where", None)

    # Apply ORDER BY from QueryIR
    if ir.order_by:
        order_exprs: list[exp.Ordered] = []
        for o in sorted(ir.order_by, key=lambda x: x.priority):
            col_expr = exp.column(o.column, table=(o.table if multi_table and o.table else None), quoted=True)
            if o.aggregate_function:
                fn_cls = {
                    "COUNT": exp.Count,
                    "SUM": exp.Sum,
                    "AVG": exp.Avg,
                    "MIN": exp.Min,
                    "MAX": exp.Max,
                }.get(o.aggregate_function.upper())
                if fn_cls is not None:
                    inner = exp.Star() if o.column == "*" else col_expr
                    col_expr = fn_cls(this=inner)
            order_exprs.append(exp.Ordered(this=col_expr, desc=(o.direction.upper() == "DESC")))
        parsed.set("order", exp.Order(expressions=order_exprs))
    else:
        parsed.set("order", None)

    # Apply LIMIT from QueryIR
    if ir.limit is not None and ir.limit.limit is not None:
        parsed.set("limit", exp.Limit(expression=exp.Literal.number(int(ir.limit.limit))))
    else:
        parsed.set("limit", None)

    # Apply GROUP BY and HAVING from QueryIR when present
    if ir.group_by:
        parsed.set(
            "group",
            exp.Group(
                expressions=[
                    exp.column(g.column, table=(g.table if multi_table and g.table else None), quoted=True)
                    for g in ir.group_by
                    if g.column
                ]
            ),
        )
    else:
        parsed.set("group", None)

    def _agg_node(agg_spec: AggregationSpec) -> exp.Expression | None:
        fn_cls = {
            "COUNT": exp.Count,
            "SUM": exp.Sum,
            "AVG": exp.Avg,
            "MIN": exp.Min,
            "MAX": exp.Max,
        }.get(agg_spec.function.upper())
        if fn_cls is None:
            return None
        if agg_spec.column == "*":
            inner: exp.Expression = exp.Star()
        else:
            col_e = exp.column(agg_spec.column, table=(agg_spec.table if multi_table and agg_spec.table else None), quoted=True)
            inner = exp.Distinct(expressions=[col_e]) if agg_spec.distinct else col_e
        node = fn_cls(this=inner)
        if agg_spec.alias:
            return exp.Alias(this=node, alias=exp.to_identifier(agg_spec.alias))
        return node

    if ir.having:
        hav_conds: list[exp.Expression] = []
        for h in ir.having:
            agg_lhs = _agg_node(AggregationSpec(function=h.function, table=h.table, column=h.column))
            if agg_lhs is None:
                continue
            rhs_val = exp.Literal.number(h.value) if isinstance(h.value, (int, float)) and not isinstance(h.value, bool) else exp.Literal.string(str(h.value))
            cmp_map = {
                ">": exp.GT, "<": exp.LT, ">=": exp.GTE, "<=": exp.LTE, "=": exp.EQ, "!=": exp.NEQ, "<>": exp.NEQ
            }
            cls_op = cmp_map.get(str(h.operator or ">").upper())
            if cls_op is not None:
                hav_conds.append(cls_op(this=agg_lhs, expression=rhs_val))
        if hav_conds:
            comb = hav_conds[0]
            for hc in hav_conds[1:]:
                comb = exp.and_(comb, hc)
            parsed.set("having", exp.Having(this=comb))
        else:
            parsed.set("having", None)
    else:
        parsed.set("having", None)

    # Apply SELECT expressions consistently for BOTH aggregate/grouped and non-aggregate QueryIR
    if ir.aggregations or ir.group_by or ir.having:
        sel_exprs: list[exp.Expression] = []
        seen_gb_cols: set[str] = set()
        for g in ir.group_by:
            if g.column:
                seen_gb_cols.add(g.column.casefold())
                sel_exprs.append(
                    exp.column(g.column, table=(g.table if multi_table and g.table else None), quoted=True)
                )
        for a in ir.aggregations:
            an = _agg_node(a)
            if an is not None:
                sel_exprs.append(an)
        if sel_exprs:
            parsed.set("expressions", sel_exprs)
    else:
        if ir.projection_explicit and ir.projection:
            proj_exprs = [
                exp.column(p.column, table=(p.table if multi_table and p.table else None), quoted=True)
                for p in ir.projection
                if p.column
            ]
            if proj_exprs:
                parsed.set("expressions", proj_exprs)
        elif not ir.projection_explicit:
            parsed.set("expressions", [exp.Star()])

    return parsed.sql(dialect="sqlite")


class FollowUpClassifier:
    """
    Multi-signal follow-up & intent-shift detector combining:
    1. Dialogue state & prior successful SQL
    2. Anaphoric pronoun & previous-result references
    3. Filter add/replace/remove/negate/range cues
    4. Projection/sorting/ranking/aggregation/grouping cues
    5. Independent new-table / disjoint-topic shift detection
    6. Explicit reset phrasing
    """

    @staticmethod
    def classify(
        question: str,
        state: DialogueState,
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        raw_q = (question or "").strip()
        if not raw_q:
            return {"is_follow_up": False, "classification": "empty", "signals": [], "confidence": 1.0}

        if not state.has_successful_query or state.last_successful_query_ir is None:
            return {
                "is_follow_up": False,
                "classification": "new_query",
                "signals": ["no_prior_successful_query"],
                "confidence": 1.0,
            }

        prev_lang = getattr(state, "last_detected_language", None) or getattr(state, "preferred_language", None)
        norm_res = MultilingualNormalizer().normalize(raw_q, schema=schema, previous_language=prev_lang)
        q = (norm_res.normalized_question or raw_q).strip()
        q_low = q.casefold()
        raw_low = raw_q.casefold()

        prev_ir = state.last_successful_query_ir
        prev_tables = set(prev_ir.required_tables)

        # 1. Explicit conversation reset phrasing (English + Telugu/Transliterated)
        reset_patterns = [
            r"^\s*start\s+over\b",
            r"^\s*new\s+(?:question|query|topic)\b",
            r"^\s*from\s+the\s+beginning\b",
            r"^\s*ignore\s+(?:the\s+)?previous\s+(?:query|question|filters?|results?)\b",
            r"^\s*forget\s+(?:the\s+)?previous\s+(?:query|question|filters?|results?)\b",
            r"^\s*(?:show|list|display|get)\s+all\s+[a-z_]+\s*[.?!]*$",
            r"\b(?:the\s+entire\s+dataset|whole\s+dataset|complete\s+dataset)\b",
            r"(?:మొదటి\s+నుండి|కొత్త\s+ప్రశ్న|modati\s+nundi|kotha\s+prasna)",
        ]
        for pat in reset_patterns:
            if re.search(pat, q_low) or re.search(pat, raw_low):
                return {
                    "is_follow_up": False,
                    "classification": "reset",
                    "signals": ["explicit_reset"],
                    "confidence": 0.98,
                }

        # Collect signals from schema overlap and delta phrasing
        linker = SemanticColumnLinker(schema)
        table_map = {
            t: info
            for t, info in (schema or {}).items()
            if isinstance(t, str) and not t.startswith("_") and isinstance(info, dict)
        }
        q_tokens = set(tokenize_identifier(q))

        mentioned_tables: set[str] = set()
        for tbl in table_map:
            t_toks = set(tokenize_identifier(tbl))
            if t_toks and t_toks.issubset(q_tokens):
                mentioned_tables.add(tbl)
            elif re.search(rf"\b{re.escape(tbl.casefold())}\b", q_low):
                mentioned_tables.add(tbl)

        links = linker.link(q)
        linked_tables = {
            lk["table"]
            for lk in (links.get("links") or [])
            if isinstance(lk, dict) and lk.get("table")
        }

        pronoun_signals = [
            p for p in (
                r"\bthem\b", r"\bthey\b", r"\btheir\b", r"\bthose\b", r"\bthese\b",
                r"\bit\b", r"\bits\b", r"\bthe\s+same\b", r"\bprevious\b", r"\babove\b",
                r"\bthe\s+others\b", r"\bamong\s+them\b",
                r"వాళ్ళ", r"వాళ్ల", r"వీరిలో", r"వారిలో", r"వాటిని",
                r"\b(?:vallalo|vaallalo|vallani|vaallani|veerilo|virilo|vatini)\b",
            )
            if re.search(p, q_low) or re.search(p, raw_low)
        ]

        delta_signals: list[str] = []
        delta_patterns = [
            ("add_filter", r"\b(?:only\s+those|also\s+include|who\s+also|and\s+those|exclude|except)\b"),
            ("replace_filter", r"\b(?:instead|rather|not\s+[A-Za-z0-9_']+,\s*[A-Za-z0-9_']+|change\s+(?:the\s+)?[a-z_ ]+\s+to|what\s+about|use\s+[a-z0-9_ ]+,\s*not)\b|బదులుగా|\bbaduluga\b"),
            ("remove_filter", r"\b(?:remove|drop|clear|ignore|without)\s+(?:the\s+|that\s+|all\s+)?[a-z_ ]*(?:filter|filters|condition|conditions|restriction|restrictions)\b|తీసివేయి|\bteesiveyi\b"),
            ("projection", r"\b(?:names?\s+only|only\s+(?:show|list|display)\s+their|show\s+all\s+details|include\s+[a-z_ ]+\s+as\s+well|remove\s+(?:the\s+)?[a-z_ ]+\s+column|only\s+names?)\b"),
            ("sorting", r"\b(?:sort\s+(?:them|these|those|it|by)|order\s+(?:them|by)|make\s+it\s+(?:desc|asc)|highest\s+[a-z_ ]*first|lowest\s+[a-z_ ]*first|sort\s+by\s+[a-z_ ]+\s+instead)\b|క్రమంలో"),
            ("ranking", r"\b(?:(?:only\s+show|show|give)\s+(?:the\s+)?(?:top|bottom)\s+\d+|increase\s+(?:the\s+)?limit\s+to\s+\d+)\b"),
            ("aggregation", r"\b(?:count\s+them|how\s+many\s+of\s+them|what\s+is\s+(?:the|their)\s+(?:total|average|sum|minimum|maximum)|replace\s+(?:average|avg|sum|total|count|min|minimum|max|maximum)\s+with|show\s+(?:the\s+)?(?:minimum|maximum|average|total)\s+instead)\b|సగటు|మొత్తం"),
            ("grouping", r"\b(?:group\s+(?:them|these|those|it)\s+by|break\s+(?:it|them|that)\s+down\s+by|for\s+each\s+group)\b"),
            ("having", r"\b(?:only\s+groups\s+(?:above|over|below|under|exceeding)|groups\s+whose)\b"),
            ("followup_starter", r"^(?:only\s+those|what\s+about|and\s+how\s+many|and\s+what|how\s+many\s+of|now\s+show|also\s+show|also\s+list)\b"),
        ]
        for label, pat in delta_patterns:
            if re.search(pat, q_low) or re.search(pat, raw_low):
                delta_signals.append(label)

        # Check disjoint table topic shift:
        # e.g., prev="customers", new question mentions only "employees" columns ("salary", "department")
        all_target_tables = mentioned_tables | linked_tables
        explicit_combine = bool(re.search(r"\b(?:join|along\s+with|together\s+with|combine\s+with)\b", q_low))
        if (
            all_target_tables
            and prev_tables
            and not all_target_tables.intersection(prev_tables)
            and not pronoun_signals
            and not explicit_combine
        ):
            return {
                "is_follow_up": False,
                "classification": "independent",
                "signals": ["disjoint_tables_new_topic", f"new_tables={sorted(all_target_tables)}"],
                "confidence": 0.92,
            }

        signals = pronoun_signals + delta_signals
        if not signals:
            # Check if question explicitly matches sample values of a previously filtered column with "What about X?" or bare "instead"
            return {
                "is_follow_up": False,
                "classification": "independent",
                "signals": ["no_contextual_cue"],
                "confidence": 0.85,
            }

        # Self-contained full query starting with "Show <table_name> ..." referencing a table already
        # WITHOUT pronouns/delta replacement cues is handled above; here we have verified pronouns or delta signals.
        return {
            "is_follow_up": True,
            "classification": "follow_up",
            "signals": signals,
            "confidence": min(1.0, 0.70 + 0.12 * len(signals)),
        }


class ConversationalIRUpdater:
    """
    Applies structured, AST-aware conversational updates directly to QueryIR
    (the authoritative query state). Generates auditable QueryIRPatchOp entries.
    """

    def __init__(self, schema: dict[str, Any], workspace_id: str = "default"):
        self.schema = schema or {}
        self.workspace_id = workspace_id
        self.engine = QueryUnderstandingEngine(self.schema, workspace_id=workspace_id)
        self.linker = SemanticColumnLinker(self.schema)
        self.table_map = {
            t: info
            for t, info in self.schema.items()
            if isinstance(t, str) and not t.startswith("_") and isinstance(info, dict)
        }

    def _resolve_col(
        self,
        phrase: str,
        preferred_tables: set[str],
        require_numeric: bool = False,
    ) -> tuple[str | None, str | None, str]:
        """Resolve (table, column, status) within active tables without guessing across ties."""
        col_entry, status, cands = self.engine._resolve_column_phrase(
            phrase,
            preferred_tables,
            require_numeric=require_numeric,
        )
        if col_entry is not None:
            return col_entry.table, col_entry.name, "resolved"
        if status == "ambiguous" and cands:
            return None, None, "ambiguous"
        return None, None, "unresolved"

    def _match_sample_value(
        self,
        text: str,
        preferred_tables: set[str],
    ) -> list[tuple[str, str, Any]]:
        """Find schema sample values mentioned cleanly in text."""
        q_low = text.casefold()
        matches: list[tuple[str, str, Any]] = []
        for tbl in preferred_tables:
            info = self.table_map.get(tbl)
            if not isinstance(info, dict):
                continue
            for col in info.get("columns", []) or []:
                if not isinstance(col, dict) or not col.get("name"):
                    continue
                cname = str(col["name"])
                for sv in col.get("sample_values", []) or []:
                    if sv is None:
                        continue
                    sval = str(sv).strip()
                    if not sval or sval.isdigit():
                        continue
                    if re.search(rf"\b{re.escape(sval.casefold())}\b", q_low):
                        matches.append((tbl, cname, sv))
                        break
        return matches

    def _replace_or_remove_in_tree(
        self,
        node: LogicalGroup | ConditionLeaf | None,
        target_column: str,
        mode: str,  # "replace" | "remove" | "replace_operator_group"
        new_leaf: ConditionLeaf | None = None,
        match_operators: set[str] | None = None,
        old_value: Any = None,
    ) -> tuple[LogicalGroup | ConditionLeaf | None, list[ConditionLeaf]]:
        """
        Recursively replace or remove only targeted ConditionLeaf nodes while
        preserving unrelated branches and nested AND/OR/NOT grouping.
        """
        changed: list[ConditionLeaf] = []
        if node is None:
            return None, changed

        if isinstance(node, ConditionLeaf):
            same_col = node.column.casefold() == target_column.casefold()
            op_ok = match_operators is None or node.operator.upper() in match_operators
            val_ok = True
            if old_value is not None:
                val_ok = str(node.value).casefold() == str(old_value).casefold()
            if same_col and op_ok and val_ok:
                changed.append(copy.deepcopy(node))
                if mode == "remove":
                    return None, changed
                return copy.deepcopy(new_leaf), changed
            return copy.deepcopy(node), changed

        new_children: list[ConditionLeaf | LogicalGroup] = []
        for ch in node.conditions:
            sub_node, sub_changed = self._replace_or_remove_in_tree(
                ch,
                target_column=target_column,
                mode=mode,
                new_leaf=new_leaf,
                match_operators=match_operators,
                old_value=old_value,
            )
            changed.extend(sub_changed)
            if sub_node is not None:
                new_children.append(sub_node)
        if not new_children:
            return None, changed
        return LogicalGroup(
            logical_operator=node.logical_operator,
            conditions=new_children,
            provenance=node.provenance,
        ), changed

    def _add_or_value_to_tree(
        self,
        node: LogicalGroup | ConditionLeaf | None,
        target_column: str,
        new_leaf: ConditionLeaf,
    ) -> tuple[LogicalGroup | None, bool]:
        """Add an alternative value (OR) onto an existing equality leaf or OR-group on the same column."""
        if node is None:
            return _wrap_as_root_and(new_leaf), False
        if isinstance(node, ConditionLeaf):
            if node.column.casefold() == target_column.casefold() and node.operator == "=":
                if str(node.value).casefold() == str(new_leaf.value).casefold():
                    return _wrap_as_root_and(node), False
                return LogicalGroup(
                    logical_operator="AND",
                    conditions=[
                        LogicalGroup(
                            logical_operator="OR",
                            conditions=[copy.deepcopy(node), copy.deepcopy(new_leaf)],
                            provenance="conversational",
                        )
                    ],
                    provenance="conversational",
                ), True
            return None, False

        if node.logical_operator == "OR":
            col_leaves = [c for c in node.conditions if isinstance(c, ConditionLeaf) and c.column.casefold() == target_column.casefold()]
            if col_leaves:
                if any(str(c.value).casefold() == str(new_leaf.value).casefold() for c in col_leaves):
                    return node, True
                return LogicalGroup(
                    logical_operator="OR",
                    conditions=list(node.conditions) + [copy.deepcopy(new_leaf)],
                    provenance=node.provenance,
                ), True

        updated_children: list[ConditionLeaf | LogicalGroup] = []
        inserted = False
        for ch in node.conditions:
            if not inserted:
                if isinstance(ch, ConditionLeaf) and ch.column.casefold() == target_column.casefold() and ch.operator == "=":
                    updated_children.append(
                        LogicalGroup(
                            logical_operator="OR",
                            conditions=[copy.deepcopy(ch), copy.deepcopy(new_leaf)],
                            provenance="conversational",
                        )
                    )
                    inserted = True
                    continue
                elif isinstance(ch, LogicalGroup):
                    sub, ok = self._add_or_value_to_tree(ch, target_column, new_leaf)
                    if ok and sub is not None:
                        updated_children.append(sub)
                        inserted = True
                        continue
            updated_children.append(copy.deepcopy(ch))

        if inserted:
            return LogicalGroup(
                logical_operator=node.logical_operator,
                conditions=updated_children,
                provenance=node.provenance,
            ), True
        return None, False

    def apply_follow_up(
        self,
        question: str,
        prev_ir: QueryIR,
        prev_analysis: dict[str, Any] | None = None,
        result_ref: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Apply conversational delta(s) cleanly to a clone of `prev_ir`.

        Returns:
          {
            "updated_ir": QueryIR,
            "patch_ops": list[dict],
            "needs_clarification": bool,
            "clarification_type": str | None,
            "clarification_message": str | None,
            "clarification_candidates": list[Any],
          }
        """
        raw_q = (question or "").strip()
        norm_res = MultilingualNormalizer().normalize(raw_q, schema=self.schema)
        q = (norm_res.normalized_question or raw_q).strip()
        q_low = q.casefold()

        if result_ref and result_ref.get("ambiguous"):
            return {
                "updated_ir": _clone_ir(prev_ir),
                "patch_ops": [],
                "needs_clarification": True,
                "clarification_type": "ambiguous_reference",
                "clarification_message": result_ref.get("ambiguity_reason") or "Ambiguous conversational reference.",
                "clarification_candidates": [],
            }

        ir = _clone_ir(prev_ir)
        ir.original_question = raw_q
        ir.normalized_question = re.sub(r"\s+", " ", q).strip()
        ir.requires_clarification = False
        ir.clarification_type = None
        ir.clarification_reasons = []

        preferred_tables = set(ir.required_tables) or set(self.table_map.keys())
        patch_ops: list[QueryIRPatchOp] = []

        # Parse fresh linguistic signals using QueryUnderstandingEngine inside the prior table scope.
        # For explicit replacement constructions ("instead of X, show Y" / "replace X with Y" /
        # "not X, use Y" / "use Y, not X"), parse ONLY the replacement target fragment when resolving
        # delta leaves so the replaced <old> value never creates a spurious duplicate replacement op.
        from intelligence.question_analyzer import QuestionAnalyzer

        delta_parse_q = q
        m_repl_target = (
            re.search(r"\binstead\s+of\s+[^,;]+[,;]\s*(?:show|list|use|find|get)?\s*(.+)$", q, re.IGNORECASE)
            or re.search(r"\breplace\s+[^,;]+?\s+with\s+(.+)$", q, re.IGNORECASE)
            or re.search(r"\bnot\s+[^,;]+,\s*(?:use|show|list)?\s*(.+)$", q, re.IGNORECASE)
            or re.search(r"^(?:use|show|list)\s+(.+?),\s*not\s+[^,;]+$", q, re.IGNORECASE)
        )
        if m_repl_target:
            cand_frag = re.sub(r"\binstead\b[.?!]*$", "", m_repl_target.group(1), flags=re.IGNORECASE).strip()
            if cand_frag:
                delta_parse_q = cand_frag

        analyzer = QuestionAnalyzer(self.schema)
        delta_analysis = prev_analysis or analyzer.analyze(delta_parse_q)
        delta_ir = self.engine.build_ir(
            delta_parse_q,
            delta_analysis,
            required_tables=list(ir.required_tables),
            intermediate_tables=list(ir.intermediate_tables),
            approved_path=list(ir.approved_paths),
            join_predicates=list(ir.join_predicates),
        )

        handled = False

        # ------------------------------------------------------------------
        # 1. CLEAR ALL FILTERS
        # ------------------------------------------------------------------
        if re.search(
            r"\b(?:clear|remove|drop|ignore)\s+(?:all|every)\s+(?:the\s+)?(?:filters?|conditions?|restrictions?)\b"
            r"|\bwithout\s+any\s+(?:filters?|conditions?|restrictions?)\b",
            q_low,
        ):
            old_where = ir.where.to_dict() if ir.where else None
            ir.where = None
            ir.date_filters = []
            patch_ops.append(QueryIRPatchOp(
                operation="clear_all_filters",
                target="WHERE",
                previous_value=old_where,
                new_value=None,
                reason="User requested removing all active filters.",
                evidence=q,
            ))
            handled = True

        # ------------------------------------------------------------------
        # 2. REMOVE TARGETED FILTER
        # ------------------------------------------------------------------
        m_rem = re.search(
            r"\b(?:remove|drop|clear|ignore|delete)\s+(?:the\s+|that\s+)?([A-Za-z0-9_ ]+?)\s+(?:filter|condition|restriction)\b",
            q_low,
        )
        if not m_rem and re.search(r"\bwithout\s+(?:that|the)\s+(?:[A-Za-z0-9_ ]+\s+)?(?:restriction|filter|condition)\b", q_low):
            m_rem_col = re.search(r"\bwithout\s+(?:that|the)\s+([A-Za-z0-9_ ]+?)\s+(?:restriction|filter|condition)\b", q_low)
            m_rem = m_rem_col

        if m_rem or (re.search(r"\b(?:remove|ignore|without)\s+(?:that|the\s+previous)\s+(?:filter|condition|restriction)\b", q_low) and not handled):
            target_phrase = m_rem.group(1).strip() if m_rem else ""
            existing_leaves = _iter_leaves(ir.where)
            if not existing_leaves:
                return {
                    "updated_ir": ir,
                    "patch_ops": [],
                    "needs_clarification": True,
                    "clarification_type": "ambiguous_followup",
                    "clarification_message": "There is no active filter to remove.",
                    "clarification_candidates": [],
                }
            if not target_phrase or target_phrase in {"previous", "last", "prior"}:
                unique_cols = list(dict.fromkeys((lf.table, lf.column) for lf in existing_leaves))
                if len(unique_cols) == 1:
                    target_tbl, target_col = unique_cols[0]
                else:
                    return {
                        "updated_ir": ir,
                        "patch_ops": [],
                        "needs_clarification": True,
                        "clarification_type": "ambiguous_followup",
                        "clarification_message": (
                            f"Multiple filters are active ({', '.join(c for _, c in unique_cols)}). "
                            "Specify which filter to remove."
                        ),
                        "clarification_candidates": [f"{t}.{c}" for t, c in unique_cols],
                    }
            else:
                target_tbl, target_col, c_status = self._resolve_col(target_phrase, preferred_tables)
                if c_status == "ambiguous" or not target_col:
                    # Also match against currently active filter column names directly
                    leaf_matches = [
                        lf for lf in existing_leaves
                        if target_phrase.casefold() in lf.column.casefold()
                        or _column_tokens(target_phrase).intersection(_column_tokens(lf.column))
                    ]
                    uniq_cols = list(dict.fromkeys((lf.table, lf.column) for lf in leaf_matches))
                    if len(uniq_cols) == 1:
                        target_tbl, target_col = uniq_cols[0]
                    else:
                        return {
                            "updated_ir": ir,
                            "patch_ops": [],
                            "needs_clarification": True,
                            "clarification_type": "ambiguous_followup",
                            "clarification_message": f"Could not uniquely identify filter '{target_phrase}' to remove.",
                            "clarification_candidates": [f"{lf.table}.{lf.column}" for lf in existing_leaves],
                        }

            new_tree, removed = self._replace_or_remove_in_tree(
                ir.where,
                target_column=target_col,
                mode="remove",
            )
            if not removed:
                return {
                    "updated_ir": ir,
                    "patch_ops": [],
                    "needs_clarification": True,
                    "clarification_type": "ambiguous_followup",
                    "clarification_message": f"No active filter on column '{target_col}' was found to remove.",
                    "clarification_candidates": [f"{lf.table}.{lf.column}" for lf in existing_leaves],
                }
            ir.where = _wrap_as_root_and(new_tree)
            patch_ops.append(QueryIRPatchOp(
                operation="remove_filter",
                target=f"{target_tbl or ''}.{target_col}",
                previous_value=[r.to_dict() for r in removed],
                new_value=None,
                reason=f"Removed filter on '{target_col}'.",
                evidence=q,
            ))
            handled = True

        # ------------------------------------------------------------------
        # 3. FILTER ADD / REPLACE / NEGATE / RANGE UPDATES
        # ------------------------------------------------------------------
        is_replace_intent = bool(
            re.search(
                r"\b(?:instead|rather|change\s+(?:the\s+)?[a-z_ ]+\s+to|replace\s+|not\s+[A-Za-z0-9_']+,|"
                r"what\s+about|instead\s+of|use\s+[a-z0-9_ ]+\s+not\s+)\b",
                q_low,
            )
        )
        is_or_include_intent = bool(
            re.search(r"\b(?:also\s+include|or\s+(?:in\s+)?[A-Za-z0-9_']+)\b", q_low)
        ) and not re.search(r"\bas\s+well\b", q_low)

        extracted_leaves = _iter_leaves(delta_ir.where)
        # Also detect replacement sample values like "Change the city to Hyderabad instead" / "What about Hyderabad?"
        if not extracted_leaves and not handled:
            # Check explicit exclusion ("Exclude Hyderabad")
            m_excl = re.search(r"\b(?:exclude|except|without)\s+([A-Za-z0-9_ '-]{2,40})$", q_low)
            if m_excl:
                smatches = self._match_sample_value(m_excl.group(1), preferred_tables)
                for tbl, col, val in smatches:
                    extracted_leaves.append(ConditionLeaf(
                        table=tbl, column=col, operator="!=", value=val, provenance="conversational", evidence=q
                    ))
            if not extracted_leaves:
                # Sample value matched alongside replace/what-about/instead/also-include
                if is_replace_intent or is_or_include_intent:
                    # Check "not X, Y instead" or "instead of X, show Y" -> prioritize Y
                    search_segment = q
                    m_instead = re.search(r"\binstead\s+of\s+([^,;]+)[,;]\s*(?:show|list|use)?\s*(.+)$", q, re.IGNORECASE)
                    m_not_comma = re.search(r"\bnot\s+[^,;]+,\s*(.+)$", q, re.IGNORECASE)
                    if m_instead:
                        search_segment = m_instead.group(2)
                    elif m_not_comma:
                        search_segment = m_not_comma.group(1)
                    smatches = self._match_sample_value(search_segment, preferred_tables)
                    if not smatches:
                        smatches = self._match_sample_value(q, preferred_tables)
                    for tbl, col, val in smatches:
                        extracted_leaves.append(ConditionLeaf(
                            table=tbl, column=col, operator="=", value=val, provenance="conversational", evidence=q
                        ))
            if not extracted_leaves:
                # Fallback explicit "Change [the] <col> to <val>"
                m_chg_col = re.search(
                    r"\bchange\s+(?:the\s+)?([A-Za-z0-9_ ]+?)\s+to\s+['\"]?([A-Za-z0-9_ .-]+?)['\"]?(?:\s+instead)?[.?!]*$",
                    q,
                    re.IGNORECASE,
                )
                if m_chg_col:
                    c_phrase = m_chg_col.group(1).strip()
                    new_raw = m_chg_col.group(2).strip()
                    ctbl, ccol, _ = self._resolve_col(c_phrase, preferred_tables)
                    if ccol and not re.match(r"^(?:minimum|maximum)\b", c_phrase, re.IGNORECASE):
                        try:
                            num = float(new_raw)
                            nval: Any = int(num) if num.is_integer() else num
                        except ValueError:
                            nval = new_raw
                        extracted_leaves.append(ConditionLeaf(
                            table=ctbl or next(iter(preferred_tables)),
                            column=ccol,
                            operator="=",
                            value=nval,
                            provenance="conversational",
                            evidence=q,
                        ))
                        is_replace_intent = True
            if not extracted_leaves and is_replace_intent:
                # Fallback "Between A and B instead" targeting unambiguous numeric condition in ir.where
                m_btw = re.search(
                    r"\bbetween\s+(-?\d+(?:\.\d+)?)\s+and\s+(-?\d+(?:\.\d+)?)\b",
                    q_low,
                )
                if m_btw:
                    lo = float(m_btw.group(1))
                    hi = float(m_btw.group(2))
                    lo_v: Any = int(lo) if lo.is_integer() else lo
                    hi_v: Any = int(hi) if hi.is_integer() else hi
                    existing_leaves = _iter_leaves(ir.where)
                    num_cols = list(dict.fromkeys(
                        (lf.table, lf.column)
                        for lf in existing_leaves
                        if lf.data_type in {"integer", "real", "numeric"} or isinstance(lf.value, (int, float))
                    ))
                    if len(num_cols) == 1:
                        ntbl, ncol = num_cols[0]
                        extracted_leaves.append(ConditionLeaf(
                            table=ntbl,
                            column=ncol,
                            operator="BETWEEN",
                            value=lo_v,
                            value_end=hi_v,
                            data_type="numeric",
                            provenance="conversational",
                            evidence=q,
                        ))

        # Check explicit numeric range / bound updates ("Change the minimum age to 30", "Use salary above 40000, not 30000", "Between 10000 and 20000 instead")
        m_min_upd = re.search(r"\bchange\s+(?:the\s+)?minimum\s+([A-Za-z0-9_ ]+?)\s+to\s+(-?\d+(?:\.\d+)?)\b", q_low)
        if m_min_upd:
            t_tbl, t_col, _ = self._resolve_col(m_min_upd.group(1), preferred_tables, require_numeric=True)
            val = float(m_min_upd.group(2))
            val = int(val) if val.is_integer() else val
            if t_col:
                extracted_leaves = [ConditionLeaf(
                    table=t_tbl or "", column=t_col, operator=">=", value=val, provenance="conversational", evidence=q
                )]
                is_replace_intent = True

        # Check "zero <col>" -> col = 0 ("remove products with zero stock" -> exclude stock = 0 -> stock != 0 or stock > 0)
        m_zero = re.search(r"\bremove\s+[a-z_ ]+\s+with\s+zero\s+([A-Za-z0-9_ ]+)\b", q_low)
        if m_zero and not extracted_leaves:
            t_tbl, t_col, _ = self._resolve_col(m_zero.group(1), preferred_tables, require_numeric=True)
            if t_col:
                extracted_leaves = [ConditionLeaf(
                    table=t_tbl or "", column=t_col, operator=">", value=0, provenance="conversational", evidence=q
                )]

        # Also handle "having zero / with zero" -> col = 0; "Exclude ..." -> !=
        if re.search(r"\b(?:exclude|not\s+those\s+with)\b", q_low) and extracted_leaves:
            for lf in extracted_leaves:
                if lf.operator == "=":
                    lf.operator = "!="

        if extracted_leaves and not handled and not delta_ir.having:
            existing_leaves = _iter_leaves(ir.where)
            existing_cols = {lf.column.casefold() for lf in existing_leaves}
            # Group replacement: if user says "Instead of CSE, show ECE" or "Use salary above 40000, not 30000",
            # ensure extracted_leaves only keeps target new value (not negated old value if QueryUnderstanding parsed both)
            if re.search(r"\b(?:instead\s+of|,\s*not\s+\d+)\b", q_low) and len(extracted_leaves) >= 2:
                # Filter out negated leaf matching "not <old>"
                filtered = [lf for lf in extracted_leaves if lf.operator not in {"!=", "<>"}]
                if filtered:
                    extracted_leaves = filtered

            for leaf in extracted_leaves:
                col_exists = leaf.column.casefold() in existing_cols
                if is_or_include_intent and col_exists and leaf.operator == "=":
                    updated_tree, added = self._add_or_value_to_tree(ir.where, leaf.column, leaf)
                    if added and updated_tree is not None:
                        ir.where = _wrap_as_root_and(updated_tree)
                        patch_ops.append(QueryIRPatchOp(
                            operation="add_filter",
                            target=f"{leaf.table}.{leaf.column}",
                            previous_value=None,
                            new_value=leaf.to_dict(),
                            reason=f"Added OR alternative '{leaf.value}' on '{leaf.column}'.",
                            evidence=q,
                        ))
                        handled = True
                        continue

                if is_replace_intent and col_exists:
                    # Target ONLY matching operator family on same column if multiple bounds exist
                    same_col_leaves = [lf for lf in existing_leaves if lf.column.casefold() == leaf.column.casefold()]
                    match_ops: set[str] | None = None
                    if len(same_col_leaves) > 1:
                        if leaf.operator in {">", ">="}:
                            match_ops = {">", ">="}
                        elif leaf.operator in {"<", "<="}:
                            match_ops = {"<", "<="}
                        elif leaf.operator in {"BETWEEN", "NOT BETWEEN"}:
                            match_ops = {"BETWEEN", "NOT BETWEEN"}
                        elif leaf.operator == "=":
                            match_ops = {"="}

                    new_tree, replaced = self._replace_or_remove_in_tree(
                        ir.where,
                        target_column=leaf.column,
                        mode="replace",
                        new_leaf=leaf,
                        match_operators=match_ops,
                    )
                    if replaced:
                        ir.where = _wrap_as_root_and(new_tree)
                        patch_ops.append(QueryIRPatchOp(
                            operation="replace_filter",
                            target=f"{leaf.table}.{leaf.column}",
                            previous_value=[r.to_dict() for r in replaced],
                            new_value=leaf.to_dict(),
                            reason=f"Replaced filter on '{leaf.column}'.",
                            evidence=q,
                        ))
                        handled = True
                        continue

                # Default: append AND condition without deleting existing bounds unless duplicate
                cur_sigs = {_condition_signature(lf) for lf in _iter_leaves(ir.where)}
                if _condition_signature(leaf) not in cur_sigs:
                    old_w = ir.where.to_dict() if ir.where else None
                    if ir.where is None:
                        ir.where = LogicalGroup(logical_operator="AND", conditions=[leaf], provenance="conversational")
                    elif ir.where.logical_operator == "AND":
                        ir.where.conditions.append(leaf)
                    else:
                        ir.where = LogicalGroup(logical_operator="AND", conditions=[ir.where, leaf], provenance="conversational")
                    patch_ops.append(QueryIRPatchOp(
                        operation="add_filter",
                        target=f"{leaf.table}.{leaf.column}",
                        previous_value=old_w,
                        new_value=leaf.to_dict(),
                        reason=f"Added AND filter '{leaf.column} {leaf.operator} {leaf.value}'.",
                        evidence=q,
                    ))
                    handled = True

        # ------------------------------------------------------------------
        # 4. AGGREGATION & GROUPING & HAVING UPDATES
        # ------------------------------------------------------------------
        # Aggregation replacement ("Replace average with maximum", "Show the minimum instead")
        m_agg_repl = re.search(
            r"\b(?:replace\s+(?:the\s+)?(?:average|avg|sum|total|count|min|minimum|max|maximum)\s+with\s+|"
            r"(?:show|use|give)\s+(?:the\s+)?)(average|avg|sum|total|count|minimum|min|maximum|max)\b(?:\s+instead)?",
            q_low,
        )
        agg_fn_norm = {
            "average": "AVG", "avg": "AVG",
            "sum": "SUM", "total": "SUM",
            "count": "COUNT",
            "minimum": "MIN", "min": "MIN",
            "maximum": "MAX", "max": "MAX",
        }
        has_new_agg = bool(delta_ir.aggregations)
        if m_agg_repl and ir.aggregations:
            new_fn = agg_fn_norm[m_agg_repl.group(1)]
            old_agg = ir.aggregations[0].to_dict()
            target_col = ir.aggregations[0].column
            if new_fn == "COUNT" and target_col == "*":
                target_col = "*"
            elif ir.aggregations[0].function == "COUNT" and target_col == "*" and new_fn != "COUNT":
                return {
                    "updated_ir": ir,
                    "patch_ops": [],
                    "needs_clarification": True,
                    "clarification_type": "aggregation_target",
                    "clarification_message": f"Which numeric column should {new_fn} aggregate?",
                    "clarification_candidates": [],
                }
            ir.aggregations[0] = AggregationSpec(
                function=new_fn,
                table=ir.aggregations[0].table,
                column=target_col,
                alias=f"{new_fn.lower()}_{target_col}" if target_col != "*" else "count_all",
                provenance="conversational",
            )
            ir.primary_intent = "count" if new_fn == "COUNT" else ("average" if new_fn == "AVG" else ("sum" if new_fn == "SUM" else ("minimum" if new_fn == "MIN" else "maximum")))
            patch_ops.append(QueryIRPatchOp(
                operation="replace_aggregation",
                target=f"{ir.aggregations[0].table}.{target_col}",
                previous_value=old_agg,
                new_value=ir.aggregations[0].to_dict(),
                reason=f"Replaced aggregation with {new_fn}.",
                evidence=q,
            ))
            handled = True
        elif has_new_agg:
            old_aggs = [a.to_dict() for a in ir.aggregations]
            ir.aggregations = list(delta_ir.aggregations)
            ir.primary_intent = delta_ir.primary_intent
            # Population hygiene: applying an aggregate to filtered rows ("Show their average spending" after "Show customers from Vizag" / sorting)
            # must clear transient non-grouped ORDER BY / LIMIT unless user also asked for Top-N ranking or explicit ordering.
            if not delta_ir.order_by and ir.order_by:
                ir.order_by = []
            if delta_ir.limit is None and ir.limit is not None and not re.search(r"\b(?:top|bottom|limit)\b", q_low):
                ir.limit = None
            # Clear row-only projections unless matching grouping columns
            if not delta_ir.group_by and not ir.group_by:
                ir.projection = []
                ir.projection_explicit = False
            patch_ops.append(QueryIRPatchOp(
                operation="set_aggregation" if not old_aggs else "replace_aggregation",
                target=",".join(f"{a.function}({a.column})" for a in ir.aggregations),
                previous_value=old_aggs,
                new_value=[a.to_dict() for a in ir.aggregations],
                reason="Updated aggregation specification while preserving filtered population.",
                evidence=q,
            ))
            handled = True

        # Grouping updates ("Group them by department", "Break it down by region")
        m_grp = re.search(r"\b(?:group(?:\s+them|\s+these|\s+those|\s+it)?\s+by|break\s+(?:it|them|that)\s+down\s+by)\s+([A-Za-z0-9_ ]+)$", re.sub(r"[?.!]+$", "", q_low))
        if delta_ir.group_by or m_grp:
            new_gb = list(delta_ir.group_by)
            if not new_gb and m_grp:
                gtbl, gcol, gstat = self._resolve_col(m_grp.group(1).strip(), preferred_tables)
                if gcol:
                    new_gb = [ProjectionItem(table=gtbl or next(iter(preferred_tables)), column=gcol, provenance="conversational")]
                elif gstat == "ambiguous":
                    return {
                        "updated_ir": ir,
                        "patch_ops": [],
                        "needs_clarification": True,
                        "clarification_type": "column_disambiguation",
                        "clarification_message": f"Ambiguous GROUP BY column '{m_grp.group(1).strip()}'.",
                        "clarification_candidates": [],
                    }
            if new_gb:
                old_gb = [g.to_dict() for g in ir.group_by]
                ir.group_by = new_gb
                # Ensure group_by columns are projected
                proj_keys = {(p.table.casefold(), p.column.casefold()) for p in ir.projection}
                for g in new_gb:
                    if (g.table.casefold(), g.column.casefold()) not in proj_keys:
                        ir.projection.insert(0, g)
                ir.projection_explicit = True
                if not ir.aggregations:
                    ir.aggregations = [AggregationSpec(
                        function="COUNT", table=new_gb[0].table, column="*", alias="count_all", provenance="inferred"
                    )]
                ir.primary_intent = "group"
                patch_ops.append(QueryIRPatchOp(
                    operation="set_grouping",
                    target=",".join(g.column for g in new_gb),
                    previous_value=old_gb,
                    new_value=[g.to_dict() for g in new_gb],
                    reason="Applied GROUP BY grouping.",
                    evidence=q,
                ))
                handled = True

        # HAVING updates ("Only groups above 10000")
        m_grp_thresh = re.search(
            r"\bonly\s+groups\s+(above|greater\s+than|over|exceeding|below|less\s+than|under|at\s+least|at\s+most)\s+(-?\d+(?:\.\d+)?)\b",
            q_low,
        )
        if delta_ir.having:
            old_hav = [h.to_dict() for h in ir.having]
            ir.having = list(delta_ir.having)
            patch_ops.append(QueryIRPatchOp(
                operation="set_having",
                target="HAVING",
                previous_value=old_hav,
                new_value=[h.to_dict() for h in ir.having],
                reason="Updated HAVING aggregate filter.",
                evidence=q,
            ))
            handled = True
        elif m_grp_thresh and (ir.aggregations or ir.group_by):
            dir_w = m_grp_thresh.group(1)
            tval = float(m_grp_thresh.group(2))
            tval = int(tval) if tval.is_integer() else tval
            hop = (
                ">" if any(w in dir_w for w in ("above", "greater", "over", "exceeding"))
                else ("<" if any(w in dir_w for w in ("below", "less", "under"))
                      else (">=" if "least" in dir_w else "<="))
            )
            agg_ref = ir.aggregations[0] if ir.aggregations else AggregationSpec(
                function="COUNT", table=next(iter(preferred_tables)), column="*", provenance="inferred"
            )
            old_hav = [h.to_dict() for h in ir.having]
            ir.having = [HavingCondition(
                function=agg_ref.function,
                table=agg_ref.table,
                column=agg_ref.column,
                operator=hop,
                value=tval,
                provenance="conversational",
            )]
            ir.primary_intent = "having"
            patch_ops.append(QueryIRPatchOp(
                operation="set_having",
                target=f"{agg_ref.function}({agg_ref.column})",
                previous_value=old_hav,
                new_value=[h.to_dict() for h in ir.having],
                reason="Applied HAVING threshold to existing grouped aggregate.",
                evidence=q,
            ))
            handled = True

        # ------------------------------------------------------------------
        # 5. PROJECTION UPDATES
        # ------------------------------------------------------------------
        if re.search(r"\bshow\s+all\s+(?:details|columns|fields)\b", q_low):
            old_proj = [p.to_dict() for p in ir.projection]
            ir.projection = []
            ir.projection_explicit = False
            patch_ops.append(QueryIRPatchOp(
                operation="replace_projection",
                target="SELECT *",
                previous_value=old_proj,
                new_value=[],
                reason="Expanded projection to all columns.",
                evidence=q,
            ))
            handled = True
        else:
            # "Include city as well"
            m_add_proj = re.search(r"\b(?:also\s+include|include)\s+([A-Za-z0-9_ ,]+?)(?:\s+as\s+well)?$", re.sub(r"[?.!]+$", "", q_low))
            m_rem_proj = re.search(r"\b(?:remove|drop|hide)\s+(?:the\s+)?([A-Za-z0-9_ ]+?)\s+(?:column|field)\b", q_low)
            m_only_proj = re.search(
                r"\b(?:show|list|display)\s+(?:only\s+)?(?:their|the)?\s*([A-Za-z0-9_ ,]+?)\s*(?:only)?$",
                re.sub(r"[?.!]+$", "", q_low),
            )
            has_proj_cue = bool(
                re.search(r"\b(?:only|names?\s+only|their\s+[a-z_]+|column|field)\b", q_low)
            ) and not extracted_leaves and not delta_ir.aggregations and not delta_ir.group_by and not delta_ir.limit

            if m_rem_proj:
                rtbl, rcol, _ = self._resolve_col(m_rem_proj.group(1).strip(), preferred_tables)
                if rcol:
                    old_proj = [p.to_dict() for p in ir.projection]
                    if not ir.projection_explicit or not ir.projection:
                        # Populate from table columns minus removed column
                        tbl_name = rtbl or next(iter(preferred_tables))
                        cols = (self.table_map.get(tbl_name) or {}).get("columns") or []
                        ir.projection = [
                            ProjectionItem(table=tbl_name, column=c["name"], provenance="conversational")
                            for c in cols
                            if isinstance(c, dict) and c.get("name") and c["name"].casefold() != rcol.casefold()
                        ]
                    else:
                        ir.projection = [p for p in ir.projection if p.column.casefold() != rcol.casefold()]
                    ir.projection_explicit = True
                    patch_ops.append(QueryIRPatchOp(
                        operation="remove_projection",
                        target=rcol,
                        previous_value=old_proj,
                        new_value=[p.to_dict() for p in ir.projection],
                        reason=f"Removed column '{rcol}' from SELECT projection.",
                        evidence=q,
                    ))
                    handled = True
            elif m_add_proj and re.search(r"\bas\s+well\b|\binclude\s+[A-Za-z_]", q_low) and not is_or_include_intent:
                ptbl, pcol, _ = self._resolve_col(m_add_proj.group(1).strip(), preferred_tables)
                if pcol:
                    old_proj = [p.to_dict() for p in ir.projection]
                    if not any(p.column.casefold() == pcol.casefold() for p in ir.projection):
                        ir.projection.append(ProjectionItem(
                            table=ptbl or next(iter(preferred_tables)),
                            column=pcol,
                            provenance="conversational",
                        ))
                    ir.projection_explicit = True
                    patch_ops.append(QueryIRPatchOp(
                        operation="add_projection",
                        target=pcol,
                        previous_value=old_proj,
                        new_value=[p.to_dict() for p in ir.projection],
                        reason=f"Added column '{pcol}' to projection.",
                        evidence=q,
                    ))
                    handled = True
            elif has_proj_cue and not delta_ir.order_by:
                target_items: list[ProjectionItem] = []
                if delta_ir.projection:
                    target_items = list(delta_ir.projection)
                elif m_only_proj:
                    phrase = re.sub(r"\bonly\b", "", m_only_proj.group(1)).strip()
                    for part in [x.strip() for x in re.split(r"\s*,\s*|\s+\band\b\s+", phrase) if x.strip()]:
                        ptbl, pcol, pstat = self._resolve_col(part, preferred_tables)
                        if pcol:
                            target_items.append(ProjectionItem(
                                table=ptbl or next(iter(preferred_tables)),
                                column=pcol,
                                provenance="conversational",
                            ))
                if target_items:
                    old_proj = [p.to_dict() for p in ir.projection]
                    ir.projection = target_items
                    ir.projection_explicit = True
                    patch_ops.append(QueryIRPatchOp(
                        operation="replace_projection",
                        target=",".join(p.column for p in target_items),
                        previous_value=old_proj,
                        new_value=[p.to_dict() for p in target_items],
                        reason="Replaced SELECT projection per conversational request.",
                        evidence=q,
                    ))
                    handled = True

        # ------------------------------------------------------------------
        # 6. SORTING & TOP-N / LIMIT UPDATES
        # ------------------------------------------------------------------
        # Direction flip ("Make it descending", "Highest first")
        if re.search(r"^\s*(?:make\s+it|change\s+(?:it|order|sorting)\s+to|sort)\s+(desc(?:ending)?|asc(?:ending)?)\b", q_low) or (
            re.search(r"\b(?:highest|largest)\s+first\b|\blowest\s+first\b", q_low) and not delta_ir.order_by
        ):
            want_dir = "DESC" if re.search(r"\b(?:desc(?:ending)?|highest|largest)\b", q_low) else "ASC"
            if ir.order_by:
                old_ord = [o.to_dict() for o in ir.order_by]
                ir.order_by[0].direction = want_dir
                patch_ops.append(QueryIRPatchOp(
                    operation="replace_ordering",
                    target=ir.order_by[0].column,
                    previous_value=old_ord,
                    new_value=[o.to_dict() for o in ir.order_by],
                    reason=f"Updated sort direction to {want_dir}.",
                    evidence=q,
                ))
                handled = True
            else:
                # Try resolving a numeric metric column ("highest salary first")
                m_high = re.search(r"\b(?:highest|largest|lowest|smallest)\s+([A-Za-z0-9_ ]+?)\s+first\b", q_low)
                otbl, ocol, _ = (
                    self._resolve_col(m_high.group(1), preferred_tables)
                    if m_high else (None, None, "unresolved")
                )
                if ocol:
                    ir.order_by = [OrderingSpec(table=otbl or "", column=ocol, direction=want_dir, priority=1, provenance="conversational")]
                    patch_ops.append(QueryIRPatchOp(
                        operation="set_ordering",
                        target=ocol,
                        previous_value=[],
                        new_value=[o.to_dict() for o in ir.order_by],
                        reason=f"Sorted by '{ocol}' {want_dir}.",
                        evidence=q,
                    ))
                    handled = True

        # Explicit ORDER BY change ("Sort them by spending in descending order", "Sort by date instead")
        if delta_ir.order_by:
            old_ord = [o.to_dict() for o in ir.order_by]
            ir.order_by = list(delta_ir.order_by)
            patch_ops.append(QueryIRPatchOp(
                operation="set_ordering" if not old_ord else "replace_ordering",
                target=",".join(f"{o.column} {o.direction}" for o in ir.order_by),
                previous_value=old_ord,
                new_value=[o.to_dict() for o in ir.order_by],
                reason="Updated ORDER BY specification.",
                evidence=q,
            ))
            handled = True

        # Limit / Top-N updates ("Only show the top 5", "Show the bottom 5 instead", "Increase the limit to 20")
        m_lim = re.search(
            r"\b(?:(?:only\s+show|show|give)\s+(?:the\s+)?(top|bottom)\s+(\d+)|"
            r"(?:increase|change|set)\s+(?:the\s+)?limit\s+to\s+(\d+))\b",
            q_low,
        )
        m_remove_lim = re.search(r"\b(?:remove|clear|drop)\s+(?:the\s+)?limit\b", q_low)
        if m_remove_lim:
            old_lim = ir.limit.to_dict() if ir.limit else None
            ir.limit = None
            patch_ops.append(QueryIRPatchOp(
                operation="remove_limit",
                target="LIMIT",
                previous_value=old_lim,
                new_value=None,
                reason="Removed LIMIT.",
                evidence=q,
            ))
            handled = True
        elif m_lim or delta_ir.limit is not None:
            lim_val = (
                int(m_lim.group(2) or m_lim.group(3))
                if m_lim else (delta_ir.limit.limit if delta_ir.limit else None)
            )
            is_bottom = bool(m_lim and (m_lim.group(1) == "bottom"))
            if lim_val is not None:
                # Top-N / Bottom-N without existing or resolved ORDER BY must ask for clarification!
                is_rank_word = bool(re.search(r"\b(top|bottom)\b", q_low))
                if is_rank_word and not ir.order_by and not ir.aggregations:
                    return {
                        "updated_ir": ir,
                        "patch_ops": [],
                        "needs_clarification": True,
                        "clarification_type": "ranking_column_required",
                        "clarification_message": (
                            f"Cannot apply {'bottom' if is_bottom else 'top'} {lim_val} without a known "
                            "ranking column. Specify which column to order by."
                        ),
                        "clarification_candidates": [],
                    }
                if is_bottom and ir.order_by:
                    ir.order_by[0].direction = "ASC"
                elif m_lim and m_lim.group(1) == "top" and ir.order_by and delta_ir.order_by == [] and "bottom" not in q_low and "asc" not in q_low:
                    # Keep DESC if top N requested on numeric metric without explicit ASC
                    if ir.order_by[0].direction == "ASC" and re.search(r"\btop\b", q_low):
                        ir.order_by[0].direction = "DESC"
                old_lim = ir.limit.to_dict() if ir.limit else None
                ir.limit = LimitSpec(limit=lim_val, is_top_n=True, provenance="conversational")
                ir.primary_intent = "ranking"
                patch_ops.append(QueryIRPatchOp(
                    operation="set_limit",
                    target="LIMIT",
                    previous_value=old_lim,
                    new_value=ir.limit.to_dict(),
                    reason=f"Updated LIMIT to {lim_val}.",
                    evidence=q,
                ))
                handled = True

        # Update complexity cleanly
        if ir.subqueries:
            ir.complexity = "subquery"
        elif ir.where and any(isinstance(c, LogicalGroup) for c in ir.where.conditions):
            ir.complexity = "nested"
        elif ir.approved_paths:
            ir.complexity = "multi_table"
        elif ir.limit and ir.limit.is_top_n:
            ir.complexity = "ranking"
        elif ir.group_by or ir.having:
            ir.complexity = "grouped"
        elif ir.aggregations:
            ir.complexity = "aggregated"
        elif ir.where:
            ir.complexity = "filtered"
        else:
            ir.complexity = "simple"

        if not handled:
            # No deterministic conversational delta matched -> clarify instead of guessing!
            return {
                "updated_ir": ir,
                "patch_ops": [],
                "needs_clarification": True,
                "clarification_type": "ambiguous_followup",
                "clarification_message": (
                    "Clarify how this follow-up should modify the previous query "
                    "(or say 'start over' to begin a new query)."
                ),
                "clarification_candidates": [],
            }

        return {
            "updated_ir": ir,
            "patch_ops": [op.to_dict() for op in patch_ops],
            "needs_clarification": False,
            "clarification_type": None,
            "clarification_message": None,
            "clarification_candidates": [],
        }
