from __future__ import annotations

import math
import re
from typing import Any


class PromptBudgetExceededError(ValueError):
    """Raised when required schema and instructions exceed the model context budget."""

    def __init__(
        self,
        message: str,
        estimated_tokens: int,
        budget_tokens: int,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.estimated_tokens = estimated_tokens
        self.budget_tokens = budget_tokens
        self.details = details or {}


class PromptBuilder:
    """
    Builds context-aware, token-budgeted prompts for dataset-agnostic
    Natural Language to SQL using SQLite.

    Preserves essential SQL safety and schema-grounding instructions while
    prioritizing relevant tables, columns, relationships, and sample values
    to fit within local CPU / Ollama context limits.
    """

    DEFAULT_MODEL_CONTEXT_WINDOW = 4096
    DEFAULT_MAX_OUTPUT_TOKENS = 256
    DEFAULT_SAFETY_MARGIN_TOKENS = 384

    def __init__(
        self,
        schema: str | dict[str, Any] = "",
        conversation_history=None,
        current_question: str = "",
        semantic_hints=None,
        resolved_context=None,
        query_plan=None,
        raw_schema: dict[str, Any] | None = None,
        model_context_window: int = DEFAULT_MODEL_CONTEXT_WINDOW,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        safety_margin_tokens: int = DEFAULT_SAFETY_MARGIN_TOKENS,
        max_prompt_tokens: int | None = None,
        pending_clarification: dict[str, Any] | None = None,
        detected_language: str | None = None,
        normalized_question: str | None = None,
    ):
        if isinstance(schema, dict) and raw_schema is None:
            self.raw_schema = schema
            self.schema = ""
        else:
            self.schema = schema or ""
            self.raw_schema = raw_schema

        self.conversation_history = conversation_history or []
        self.current_question = current_question or ""
        self.semantic_hints = semantic_hints or []
        self.resolved_context = resolved_context or {}
        self.query_plan = query_plan or {}
        self.pending_clarification = pending_clarification
        self.detected_language = (detected_language or "").strip() or None
        self.normalized_question = (normalized_question or "").strip() or None

        self.model_context_window = max(512, int(model_context_window))
        self.max_output_tokens = max(64, int(max_output_tokens))
        self.safety_margin_tokens = max(64, int(safety_margin_tokens))

        computed_budget = (
            self.model_context_window
            - self.max_output_tokens
            - self.safety_margin_tokens
        )
        if max_prompt_tokens is not None:
            self.max_prompt_tokens = max(128, int(max_prompt_tokens))
        else:
            self.max_prompt_tokens = max(256, computed_budget)

        self.last_prompt_stats: dict[str, Any] = {}

    # ========================================================
    # TOKEN ESTIMATION (CONSERVATIVE)
    # ========================================================

    @staticmethod
    def estimate_tokens(text: str) -> int:
        """
        Conservatively estimate token count when an exact model tokenizer
        is not invoked offline.

        Empirically calibrated against Qwen 2.5 1.5B in Ollama (where prose +
        schema measured ~5.26 chars/token), using a stricter 3.5 chars/token
        divisor and 1.35x whitespace-word floor to protect dense SQL/JSON.
        """
        if not text:
            return 0
        char_estimate = math.ceil(len(text) / 3.5)
        word_estimate = math.ceil(len(re.findall(r"\S+", text)) * 1.35)
        return max(char_estimate, word_estimate)

    # ========================================================
    # IDENTIFIER & RELEVANCE HELPERS
    # ========================================================

    @staticmethod
    def _normalize_term(value: str) -> str:
        return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value).casefold()).split())

    def _get_table_map(self) -> dict[str, dict[str, Any]]:
        if not isinstance(self.raw_schema, dict):
            return {}
        return {
            name: info
            for name, info in self.raw_schema.items()
            if isinstance(name, str)
            and not name.startswith("_")
            and isinstance(info, dict)
        }

    def _collect_relevance_signals(self) -> dict[str, Any]:
        table_map = self._get_table_map()
        question_norm = self._normalize_term(self.current_question)
        question_tokens = set(question_norm.split())

        hinted_tables: set[str] = set()
        hinted_columns: set[tuple[str, str]] = set()
        for hint in self.semantic_hints:
            if not isinstance(hint, dict):
                continue
            tbl = hint.get("table") or hint.get("table_name")
            col = hint.get("column")
            if isinstance(tbl, str) and tbl in table_map:
                hinted_tables.add(tbl)
                if isinstance(col, str):
                    hinted_columns.add((tbl, col.casefold()))

        plan_tables: set[str] = set()
        plan_columns: set[tuple[str, str]] = set()
        join_required = bool(
            isinstance(self.query_plan, dict)
            and (self.query_plan.get("join") or {}).get("required_or_likely")
        )
        if isinstance(self.query_plan, dict):
            for tbl in (
                list(self.query_plan.get("tables") or [])
                + list(self.query_plan.get("required_tables") or [])
                + list(self.query_plan.get("intermediate_tables") or [])
            ):
                if isinstance(tbl, str) and tbl in table_map:
                    plan_tables.add(tbl)
            has_explicit_plan_tables = bool(plan_tables)
            for item in self.query_plan.get("explicit_output_candidates") or []:
                if isinstance(item, dict):
                    tbl = item.get("table")
                    col = item.get("column")
                    if isinstance(tbl, str) and tbl in table_map:
                        if not has_explicit_plan_tables or join_required:
                            plan_tables.add(tbl)
                        if tbl in plan_tables and isinstance(col, str):
                            plan_columns.add((tbl, col.casefold()))

            if join_required or not has_explicit_plan_tables:
                join_info = self.query_plan.get("join") or {}
                rel_keys = ("verified_relationships", "approved_path", "relationship_candidates") if join_required else ("verified_relationships", "approved_path")
                for rel_key in rel_keys:
                    for rel in join_info.get(rel_key) or []:
                        if not isinstance(rel, dict):
                            continue
                        lt = rel.get("left_table") or rel.get("source_table")
                        rt = rel.get("right_table") or rel.get("target_table")
                        lc = rel.get("left_column") or rel.get("source_column")
                        rc = rel.get("right_column") or rel.get("target_column")
                        if rel_key in ("verified_relationships", "approved_path") or (
                            lt in hinted_tables or rt in hinted_tables
                            or lt in plan_tables or rt in plan_tables
                        ):
                            if isinstance(lt, str) and lt in table_map:
                                plan_tables.add(lt)
                                if isinstance(lc, str):
                                    plan_columns.add((lt, lc.casefold()))
                            if isinstance(rt, str) and rt in table_map:
                                plan_tables.add(rt)
                                if isinstance(rc, str):
                                    plan_columns.add((rt, rc.casefold()))

        history_tables: set[str] = set()
        for item in self.conversation_history:
            if not isinstance(item, dict):
                continue
            prev_sql = str(item.get("generated_sql") or "").casefold()
            for tbl in table_map:
                if re.search(rf"\b{re.escape(tbl.casefold())}\b", prev_sql):
                    history_tables.add(tbl)

        resolved_text = " ".join(
            str(c) for c in (self.resolved_context.get("merged_conditions") or [])
        ).casefold()

        mentioned_tables: set[str] = set()
        mentioned_columns: set[tuple[str, str]] = set()
        for tbl, info in table_map.items():
            tbl_norm = self._normalize_term(tbl)
            if tbl_norm and tbl_norm in question_norm:
                mentioned_tables.add(tbl)
            for col in info.get("columns", []) or []:
                if not isinstance(col, dict):
                    continue
                col_name = str(col.get("name") or "")
                col_norm = self._normalize_term(col_name)
                if not col_norm:
                    continue
                col_words = set(col_norm.split())
                if (
                    col_norm in question_norm
                    or (col_words and col_words.issubset(question_tokens))
                    or col_name.casefold() in resolved_text
                ):
                    mentioned_columns.add((tbl, col_name.casefold()))
                    mentioned_tables.add(tbl)

        join_required = bool(isinstance(self.query_plan, dict) and (self.query_plan.get("join") or {}).get("required_or_likely"))
        # If query_plan explicitly scoped a single-table (non-join) plan, use only plan_tables
        # so unrelated FKs or keyword matches do not re-introduce extraneous tables.
        if plan_tables and not join_required:
            relevant_tables = set(plan_tables)
        else:
            # If query_plan listed every table by fallback when nothing was mentioned,
            # prefer hinted/mentioned/history tables when those exist.
            focused_tables = hinted_tables | mentioned_tables | history_tables | plan_tables
            if focused_tables:
                # Expand by 1-hop declared FK or verified relationships from focused tables.
                expanded = set(focused_tables)
                for tbl in list(focused_tables):
                    for fk in table_map[tbl].get("foreign_keys", []) or []:
                        ref = fk.get("references_table") if isinstance(fk, dict) else None
                        if isinstance(ref, str) and ref in table_map:
                            expanded.add(ref)
                for rel in (self.raw_schema or {}).get("_relationships", []) or []:
                    if not isinstance(rel, dict):
                        continue
                    lt, rt = rel.get("left_table"), rel.get("right_table")
                    if rel.get("verified") is True and (lt in focused_tables or rt in focused_tables):
                        if isinstance(lt, str) and lt in table_map:
                            expanded.add(lt)
                        if isinstance(rt, str) and rt in table_map:
                            expanded.add(rt)
                relevant_tables = expanded
            else:
                relevant_tables = set(table_map.keys())

        return {
            "relevant_tables": relevant_tables,
            "relevant_columns": hinted_columns | plan_columns | mentioned_columns,
            "hinted_columns": hinted_columns,
            "question_tokens": question_tokens,
        }

    # ========================================================
    # DYNAMIC SCHEMA FORMATTING
    # ========================================================

    @staticmethod
    def _is_numeric_type(col_type: str) -> bool:
        t = col_type.upper()
        return any(tok in t for tok in ("INT", "REAL", "FLOAT", "DOUBLE", "NUMERIC", "DECIMAL"))

    @staticmethod
    def _is_date_or_category_helpful(col_name: str, col_type: str, samples: list[Any]) -> bool:
        name_lower = col_name.casefold()
        if any(tok in name_lower for tok in ("date", "time", "status", "type", "city", "dept", "department", "gender", "category")):
            return True
        if PromptBuilder._is_numeric_type(col_type):
            return False
        # Categorical text columns with modest distinct sample sets help grounding.
        return 0 < len(samples) <= 10

    def _format_schema_section(
        self,
        include_non_relevant_tables: bool = True,
        sample_mode: str = "smart",
        max_samples_per_col: int = 4,
    ) -> str:
        table_map = self._get_table_map()
        if not table_map:
            if self.schema.strip():
                return self.schema.strip()
            return "No tables are currently available in the schema."

        signals = self._collect_relevance_signals()
        relevant_tables = signals["relevant_tables"]
        relevant_columns = signals["relevant_columns"]
        hinted_columns = signals["hinted_columns"]

        ordered_tables = sorted(
            table_map.keys(),
            key=lambda t: (0 if t in relevant_tables else 1, t),
        )
        if not include_non_relevant_tables and relevant_tables:
            ordered_tables = [t for t in ordered_tables if t in relevant_tables]

        lines: list[str] = []
        omitted_tables = [t for t in table_map if t not in ordered_tables]

        for table_name in ordered_tables:
            table_info = table_map[table_name]
            lines.append(f"TABLE: {table_name}")

            fk_cols: set[str] = set()
            fk_lines: list[str] = []
            for fk in table_info.get("foreign_keys", []) or []:
                if not isinstance(fk, dict):
                    continue
                local_cols = fk.get("column") or []
                ref_cols = fk.get("references_column") or []
                if not isinstance(local_cols, list):
                    local_cols = [local_cols]
                if not isinstance(ref_cols, list):
                    ref_cols = [ref_cols]
                for c in local_cols:
                    fk_cols.add(str(c).casefold())
                ref_table = fk.get("references_table", "UNKNOWN")
                if include_non_relevant_tables or ref_table in ordered_tables:
                    fk_lines.append(
                        f"  FK: {table_name}.{', '.join(map(str, local_cols))} "
                        f"-> {ref_table}.{', '.join(map(str, ref_cols))}"
                    )

            columns = [
                col for col in (table_info.get("columns") or [])
                if isinstance(col, dict) and isinstance(col.get("name"), str)
            ]

            def _col_priority(col: dict[str, Any]) -> tuple[int, str]:
                cname = col["name"]
                key = (table_name, cname.casefold())
                if key in hinted_columns:
                    return (0, cname)
                if key in relevant_columns:
                    return (1, cname)
                if col.get("primary_key") or cname.casefold() in fk_cols:
                    return (2, cname)
                return (3, cname)

            for col in sorted(columns, key=_col_priority):
                cname = col["name"]
                ctype = str(col.get("type") or "TEXT")
                flags = []
                if col.get("primary_key"):
                    flags.append("PK")
                if cname.casefold() in fk_cols:
                    flags.append("FK")
                flag_text = f", {', '.join(flags)}" if flags else ""

                sample_text = ""
                samples = [
                    str(v)[:40]
                    for v in (col.get("sample_values") or [])
                    if v is not None and str(v).strip() != ""
                ]
                key = (table_name, cname.casefold())
                if sample_mode != "none" and samples:
                    if sample_mode == "hints_only":
                        keep_samples = key in hinted_columns or key in relevant_columns
                        limit = min(2, max_samples_per_col)
                    else:
                        keep_samples = (
                            key in hinted_columns
                            or key in relevant_columns
                            or self._is_date_or_category_helpful(cname, ctype, samples)
                        )
                        limit = max_samples_per_col
                    if keep_samples:
                        sample_text = f" | samples: {', '.join(samples[:limit])}"

                lines.append(f"- {cname} ({ctype}{flag_text}){sample_text}")

            lines.extend(fk_lines)

        # Include verified or relevant candidate relationships cleanly.
        relationships = (self.raw_schema or {}).get("_relationships", []) or []
        rel_lines: list[str] = []
        included_set = set(ordered_tables)
        for rel in relationships:
            if not isinstance(rel, dict):
                continue
            lt = rel.get("left_table")
            rt = rel.get("right_table")
            if lt not in included_set or rt not in included_set:
                continue
            verified = bool(rel.get("verified"))
            if not verified and (lt not in relevant_tables and rt not in relevant_tables):
                continue
            tag = "verified" if verified else f"candidate, confidence={rel.get('confidence', 'unknown')}"
            rel_lines.append(
                f"- {lt}.{rel.get('left_column')} = {rt}.{rel.get('right_column')} ({tag})"
            )

        if rel_lines:
            lines.append("RELATIONSHIPS:")
            lines.extend(rel_lines)

        if omitted_tables:
            lines.append(
                f"NOTE: {len(omitted_tables)} unrelated table(s) omitted. "
                "Use ONLY the table(s) shown in SCHEMA above; do NOT reference or JOIN any omitted tables."
            )

        return "\n".join(lines)

    # ========================================================
    # COMPACT PLAN, RESOLVED CONTEXT, HINTS & HISTORY
    # ========================================================

    @staticmethod
    def _format_condition_tree(node: dict[str, Any] | None) -> str:
        """Render structured QueryIR LogicalGroup / ConditionLeaf concisely with parentheses."""
        if not isinstance(node, dict):
            return ""
        if "logical_operator" in node:
            op = str(node.get("logical_operator") or "AND").upper()
            children = [
                PromptBuilder._format_condition_tree(ch)
                for ch in (node.get("conditions") or [])
            ]
            children = [c for c in children if c]
            if not children:
                return ""
            if op == "NOT":
                return f"NOT ({children[0]})"
            if len(children) == 1:
                return children[0]
            return "(" + f" {op} ".join(children) + ")"

        tbl = str(node.get("table") or "").strip()
        col = str(node.get("column") or "").strip()
        fq = f"{tbl}.{col}" if tbl and col else col
        op = str(node.get("operator") or "=").upper()

        def _lit(v: Any) -> str:
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return str(v)
            return repr(str(v))

        if op in {"IS NULL", "IS NOT NULL"}:
            return f"{fq} {op}"
        if op in {"BETWEEN", "NOT BETWEEN"}:
            return f"{fq} {op} {_lit(node.get('value'))} AND {_lit(node.get('value_end'))}"
        if op in {"IN", "NOT IN"}:
            vals = ", ".join(_lit(v) for v in (node.get("values") or []))
            return f"{fq} {op} ({vals})"
        return f"{fq} {op} {_lit(node.get('value'))}"

    def _build_query_plan_section(self) -> str:
        if not self.query_plan:
            return "None"

        join_info = self.query_plan.get("join") or {}
        agg_info = self.query_plan.get("aggregation") or {}
        ord_info = self.query_plan.get("ordering") or {}
        flt_info = self.query_plan.get("filters") or {}
        plan_tbl_list = list(self.query_plan.get("tables") or [])
        plan_tbl_set = set(plan_tbl_list)

        ops_list = [str(o) for o in (self.query_plan.get("operations") or [])]
        struct_conds = flt_info.get("structured_conditions")
        having_items = agg_info.get("having") or []
        if having_items and not isinstance(struct_conds, dict):
            ops_list = [o for o in ops_list if o != "filter"]

        parts = [
            f"operation={self.query_plan.get('operation', 'lookup')}",
            f"operations={','.join(ops_list)}",
            f"tables={','.join(plan_tbl_list)}",
        ]
        if not join_info.get("required_or_likely") and len(plan_tbl_list) == 1:
            parts.append(
                f"scope=Single-table query on '{plan_tbl_list[0]}'; use ONLY '{plan_tbl_list[0]}' and do NOT JOIN other tables."
            )

        qir = self.query_plan.get("query_ir") if isinstance(self.query_plan.get("query_ir"), dict) else {}
        proj_sec = qir.get("projection") or {}
        proj_explicit = bool(proj_sec.get("explicit", True))
        proj_items = proj_sec.get("items") or []
        if proj_explicit and proj_items and not (agg_info.get("items") or []) and not (agg_info.get("group_by") or []):
            p_cols = ", ".join(
                f"{p.get('table')}.{p.get('column')}" if p.get("table") else str(p.get("column"))
                for p in proj_items
                if isinstance(p, dict) and p.get("column")
            )
            if p_cols:
                parts.append(f"projection=SELECT ONLY ({p_cols}); do NOT use SELECT * or include extra columns.")
        elif not proj_explicit and not (agg_info.get("items") or []) and not (agg_info.get("group_by") or []) and not (ord_info.get("requested")):
            parts.append("projection=SELECT * (user requested matching rows without naming specific columns)")

        explicit_cols = [
            c for c in (self.query_plan.get("explicit_output_candidates") or [])
            if not isinstance(c, dict) or not plan_tbl_set or c.get("table") in plan_tbl_set
        ]
        if explicit_cols:
            col_strs = [
                f"{c.get('table')}.{c.get('column')}" if isinstance(c, dict) else str(c)
                for c in explicit_cols[:12]
            ]
            parts.append(f"relevant_columns={', '.join(col_strs)}")

        if agg_info.get("type"):
            parts.append(f"aggregation={agg_info['type']}")
        agg_items = agg_info.get("items") or []
        if agg_items:
            agg_strs = [
                f"{a.get('function')}({'DISTINCT ' if a.get('distinct') else ''}{a.get('table')}.{a.get('column')})"
                for a in agg_items[:4]
                if isinstance(a, dict)
            ]
            if agg_strs:
                parts.append("aggregations=" + ", ".join(agg_strs))
        if agg_info.get("multi_table_risk"):
            parts.append("multi_table_aggregation_risk=true (pre-aggregate parent metrics or avoid duplicating rows)")

        group_by = agg_info.get("group_by") or []
        if group_by:
            gb_strs = [f"{g.get('table')}.{g.get('column')}" for g in group_by if isinstance(g, dict)]
            if gb_strs:
                parts.append("group_by=" + ", ".join(gb_strs))
        if having_items:
            hv_strs = [
                f"{h.get('function')}({h.get('table')}.{h.get('column')}) {h.get('operator')} {h.get('value')}"
                for h in having_items[:4]
                if isinstance(h, dict)
            ]
            if hv_strs:
                parts.append("having=" + "; ".join(hv_strs))
                gb_cols_hint = ", ".join(
                    str(g.get("column")) for g in (group_by or []) if isinstance(g, dict) and g.get("column")
                )
                first_h = having_items[0] if isinstance(having_items[0], dict) else {}
                tbl_hint = first_h.get("table") or (tables[0] if tables else "table")
                agg_expr_hint = (
                    f"{first_h.get('function', 'SUM')}({first_h.get('column', 'col')}) "
                    f"{first_h.get('operator', '>')} {first_h.get('value', '')}"
                ).strip()
                if gb_cols_hint:
                    parts.append(
                        f"having_sql_shape=SELECT {gb_cols_hint} FROM {tbl_hint} "
                        f"GROUP BY {gb_cols_hint} HAVING {agg_expr_hint} "
                        f"(NEVER write WHERE {first_h.get('column', 'col')} {first_h.get('operator', '>')} {first_h.get('value', '')})"
                    )
                if agg_items:
                    parts.append(
                        "having_rule=Include the requested aggregate(s) in SELECT, add GROUP BY, and filter using HAVING (NEVER put aggregate thresholds in WHERE)."
                    )
                else:
                    parts.append(
                        "having_rule=Select the grouping column(s), add GROUP BY, and filter groups using HAVING (NEVER put aggregate thresholds in WHERE). Projecting the HAVING aggregate in SELECT is optional unless requested."
                    )

        if isinstance(struct_conds, dict):
            cond_expr = self._format_condition_tree(struct_conds)
            if cond_expr:
                parts.append(f"structured_filters={cond_expr}")
                if (
                    str(struct_conds.get("logical_operator") or "").upper() == "AND"
                    and any(
                        isinstance(ch, dict) and str(ch.get("logical_operator") or "").upper() == "OR"
                        for ch in (struct_conds.get("conditions") or [])
                    )
                ):
                    parts.append(
                        "logic_rule=Preserve parentheses (...) around the OR condition inside AND (or use IN (...)) because SQL binds AND tighter than OR."
                    )
        elif flt_info.get("needs_filter_interpretation"):
            parts.append("filters_requested=true")

        date_filters = flt_info.get("date_filters") or []
        if date_filters:
            df_strs = [
                f"{d.get('table')}.{d.get('column')}:{d.get('kind')}[{d.get('start_date') or ''}..{d.get('end_date') or ''}]"
                for d in date_filters[:4]
                if isinstance(d, dict)
            ]
            if df_strs:
                parts.append("date_filters=" + ", ".join(df_strs))

        if ord_info.get("requested"):
            ord_items = ord_info.get("items") or []
            if ord_items:
                o_strs = [
                    f"{(o.get('aggregate_function') + '(' + str(o.get('column')) + ')') if o.get('aggregate_function') else str(o.get('column'))} {o.get('direction', 'ASC')}"
                    for o in ord_items[:4]
                    if isinstance(o, dict)
                ]
                parts.append("order_by=" + ", ".join(o_strs))
            else:
                parts.append(f"order_direction={ord_info.get('direction_hint') or 'unspecified'}")

        lim = self.query_plan.get("limiting")
        if isinstance(lim, dict) and lim.get("limit") is not None:
            parts.append(f"limit={lim.get('limit')} (top_n={bool(lim.get('is_top_n'))})")

        subqueries = self.query_plan.get("subqueries") or []
        if subqueries:
            sq_strs = [str(s.get("pattern")) for s in subqueries if isinstance(s, dict)]
            if sq_strs:
                parts.append("subquery_patterns=" + ", ".join(sq_strs))

        if self.query_plan.get("distinct"):
            parts.append("distinct=true")

        if join_info.get("required_or_likely"):
            inter = join_info.get("intermediate_tables") or self.query_plan.get("intermediate_tables") or []
            if inter:
                parts.append(f"intermediate_tables={','.join(str(t) for t in inter)}")
            predicates = join_info.get("join_predicates") or []
            verified = join_info.get("approved_path") or join_info.get("verified_relationships") or []
            if predicates:
                p_str = "; ".join(
                    str(p.get("on")) for p in predicates if isinstance(p, dict) and p.get("on")
                )
                parts.append(f"join_required=true; approved_join_predicates=[{p_str}]")
            elif verified:
                v_str = "; ".join(
                    f"{r.get('left_table')}.{r.get('left_column')}={r.get('right_table')}.{r.get('right_column')}"
                    for r in verified if isinstance(r, dict)
                )
                parts.append(f"join_required=true; verified_joins=[{v_str}]")
            else:
                parts.append("join_required=true; verified_joins=[] (do not invent join keys)")

        warnings = self.query_plan.get("warnings") or []
        if warnings and self.query_plan.get("needs_clarification"):
            parts.append("warnings=" + " | ".join(str(w) for w in warnings[:2]))

        return "\n".join(parts)

    def _build_resolved_context_section(self) -> str:
        if not isinstance(self.resolved_context, dict):
            return "None"

        conditions = self.resolved_context.get("merged_conditions") or []
        formatted = [
            f"- {c}" for c in conditions if isinstance(c, str) and c.strip()
        ]
        # During follow-ups, surface preserved aggregations/grouping from authoritative query_plan
        if self.resolved_context.get("is_follow_up") and isinstance(self.query_plan, dict):
            agg_info = self.query_plan.get("aggregation") or {}
            agg_items = agg_info.get("items") or []
            if agg_items:
                agg_strs = [
                    f"{a.get('function')}({'*' if a.get('column') == '*' else str(a.get('column'))})"
                    for a in agg_items
                    if isinstance(a, dict)
                ]
                if agg_strs:
                    formatted.append(
                        f"- PRESERVED_AGGREGATION (must keep in SELECT): {', '.join(agg_strs)}"
                    )
            gb_items = agg_info.get("group_by") or []
            if gb_items:
                gb_strs = [str(g.get("column")) for g in gb_items if isinstance(g, dict) and g.get("column")]
                if gb_strs:
                    formatted.append(f"- PRESERVED_GROUP_BY: {', '.join(gb_strs)}")
        if not formatted:
            return "None"
        return "\n".join(formatted)

    def _build_conversation_section(self, max_turns: int = 2) -> str:
        if not self.conversation_history or max_turns <= 0:
            if not self.pending_clarification:
                return "None"

        def _shorten(value: Any, limit: int) -> str:
            text = str(value or "").strip()
            return text if len(text) <= limit else text[:limit].rstrip() + "..."

        sections = []
        if self.conversation_history and max_turns > 0:
            for item in self.conversation_history[-max_turns:]:
                if not isinstance(item, dict):
                    continue
                q_txt = item.get("original_query") or item.get("original_message") or ""
                sql_txt = item.get("generated_sql") or ""
                turn_no = item.get("turn") or item.get("sequence_number") or ""
                sections.append(
                    f"Turn {turn_no}: Q={_shorten(q_txt, 180)} | SQL={_shorten(sql_txt, 240)}"
                )

        if isinstance(self.pending_clarification, dict) and self.pending_clarification.get("status") == "pending":
            sections.append(
                f"Pending Clarification ({self.pending_clarification.get('clarification_type', '')}): "
                f"{_shorten(self.pending_clarification.get('message', ''), 160)}"
            )

        return "\n".join(sections) if sections else "None"

    def _build_semantic_section(self) -> str:
        if not self.semantic_hints:
            return "None"

        lines = []
        for hint in self.semantic_hints:
            if not isinstance(hint, dict):
                continue
            lines.append(
                f"- {hint.get('table', '')}.{hint.get('column', '')} "
                f"{hint.get('operator', '=')} {hint.get('value', '')!r} "
                f"({hint.get('type', '')})"
            )
        return "\n".join(lines) if lines else "None"

    # ========================================================
    # ESSENTIAL SQL SAFETY & GROUNDING RULES
    # ========================================================

    @staticmethod
    def _core_instructions() -> str:
        return (
            "RULES:\n"
            "1. Output ONLY ONE read-only SQLite SELECT query (or WITH ... SELECT). "
            "No markdown fences, comments, explanations, or placeholders. "
            "Never generate INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, ATTACH, DETACH, or PRAGMA.\n"
            "2. Use ONLY exact physical table and column names from SCHEMA (preserve spaces/trailing spaces/dots "
            "and quote unusual identifiers with double quotes).\n"
            "3. Match the requested operation: SHOW/LIST/FIND -> select records (if specific columns are not named, "
            "SELECT * or all entity columns is allowed; otherwise select requested columns); HOW MANY -> COUNT(*); AVERAGE -> AVG(col); "
            "TOTAL/SUM -> SUM(col); MIN/MAX -> MIN(col)/MAX(col); per-category -> GROUP BY; aggregate filters -> HAVING; "
            "Top-N/ranking -> ORDER BY ... LIMIT N (NOT scalar MAX/MIN); sorting without count -> ORDER BY without LIMIT.\n"
            "4. Quote string literals with single quotes ('val'); keep numeric literals unquoted; preserve parentheses "
            "for AND/OR groups, BETWEEN, IN/NOT IN, LIKE, and IS NULL / IS NOT NULL.\n"
            "5. If RESOLVED_CONDITIONS are present, include every listed filter and do not restore replaced filters from earlier turns.\n"
            "6. Use JOIN only when multiple tables are required and supported by FK/verified relationships; use table aliases and qualify ambiguous columns.\n"
            "7. If schema or join ambiguity cannot be resolved safely, output NEEDS_CLARIFICATION.\n"
            "8. Preserve exact SCHEMA table/column names and DB literal values; never translate identifiers into English/Telugu."
        )

    # ========================================================
    # BUDGETED PROMPT RENDERING
    # ========================================================

    def _assemble_prompt(
        self,
        schema_text: str,
        plan_text: str,
        resolved_text: str,
        hints_text: str,
        history_text: str,
    ) -> str:
        lang_lines = ""
        if self.detected_language and self.detected_language != "en":
            lang_lines += f"SOURCE_LANGUAGE: {self.detected_language}\n"
        if (
            self.normalized_question
            and self.normalized_question != self.current_question.strip()
        ):
            lang_lines += f"NORMALIZED_QUERY: {self.normalized_question}\n"
        return (
            "You are an expert SQLite Natural Language to SQL engine.\n"
            "Convert the QUESTION into ONE valid, read-only SQLite SELECT query.\n\n"
            f"SCHEMA:\n{schema_text}\n\n"
            f"QUESTION:\n{lang_lines}{self.current_question.strip()}\n\n"
            f"QUERY_PLAN:\n{plan_text}\n\n"
            f"RESOLVED_CONDITIONS:\n{resolved_text}\n\n"
            f"SEMANTIC_HINTS:\n{hints_text}\n\n"
            f"CONVERSATION_HISTORY:\n{history_text}\n\n"
            f"{self._core_instructions()}"
        ).strip()

    def _render_within_budget(
        self,
        builder_fn,
    ) -> str:
        is_follow_up = bool(
            isinstance(self.resolved_context, dict)
            and self.resolved_context.get("is_follow_up", False)
        )
        plan_tables = self.query_plan.get("tables") or []
        join_req = bool((self.query_plan.get("join") or {}).get("required_or_likely"))
        # When the validated query plan resolved a single-table (or non-join) scope,
        # omit unrelated tables from Stage 1 so small CPU models do not invent spurious JOINs.
        stage1_non_relevant = not bool(plan_tables and not join_req)
        attempts = [
            {"include_non_relevant": stage1_non_relevant, "sample_mode": "smart", "max_samples": 4, "max_turns": 2},
            {"include_non_relevant": stage1_non_relevant, "sample_mode": "hints_only", "max_samples": 2, "max_turns": 1 if is_follow_up else 0},
            {"include_non_relevant": False, "sample_mode": "hints_only", "max_samples": 2, "max_turns": 1 if is_follow_up else 0},
            {"include_non_relevant": False, "sample_mode": "none", "max_samples": 0, "max_turns": 1 if is_follow_up else 0},
        ]

        plan_text = self._build_query_plan_section()
        resolved_text = self._build_resolved_context_section()
        hints_text = self._build_semantic_section()

        last_prompt = ""
        last_tokens = 0
        for stage_idx, cfg in enumerate(attempts, start=1):
            schema_text = self._format_schema_section(
                include_non_relevant_tables=cfg["include_non_relevant"],
                sample_mode=cfg["sample_mode"],
                max_samples_per_col=cfg["max_samples"],
            )
            history_text = self._build_conversation_section(max_turns=cfg["max_turns"])
            candidate = builder_fn(schema_text, plan_text, resolved_text, hints_text, history_text)
            est_tokens = self.estimate_tokens(candidate)
            last_prompt = candidate
            last_tokens = est_tokens
            if est_tokens <= self.max_prompt_tokens:
                self.last_prompt_stats = {
                    "chars": len(candidate),
                    "estimated_tokens": est_tokens,
                    "budget_tokens": self.max_prompt_tokens,
                    "context_window": self.model_context_window,
                    "max_output_tokens": self.max_output_tokens,
                    "budget_stage": stage_idx,
                    "schema_chars": len(schema_text),
                }
                return candidate

        self.last_prompt_stats = {
            "chars": len(last_prompt),
            "estimated_tokens": last_tokens,
            "budget_tokens": self.max_prompt_tokens,
            "context_window": self.model_context_window,
            "max_output_tokens": self.max_output_tokens,
            "budget_stage": len(attempts),
            "exceeded": True,
        }
        raise PromptBudgetExceededError(
            f"Prompt requires ~{last_tokens} estimated tokens, exceeding the configured "
            f"prompt budget of {self.max_prompt_tokens} tokens (context window {self.model_context_window}). "
            "Reduce the number of tables or narrow your question scope.",
            estimated_tokens=last_tokens,
            budget_tokens=self.max_prompt_tokens,
            details=self.last_prompt_stats,
        )

    def build_prompt(self) -> str:
        return self._render_within_budget(self._assemble_prompt)

    def build_correction_prompt(
        self,
        original_prompt: str,
        generated_sql: str,
        validation_errors=None,
    ) -> str:
        validation_errors = validation_errors or []
        errors_text = "\n".join(f"- {error}" for error in validation_errors) or "None"

        def _assemble_correction(
            schema_text: str,
            plan_text: str,
            resolved_text: str,
            hints_text: str,
            history_text: str,
        ) -> str:
            lang_lines = ""
            if self.detected_language and self.detected_language != "en":
                lang_lines += f"SOURCE_LANGUAGE: {self.detected_language}\n"
            if (
                self.normalized_question
                and self.normalized_question != self.current_question.strip()
            ):
                lang_lines += f"NORMALIZED_QUERY: {self.normalized_question}\n"
            return (
                "You are an expert SQLite SQL correction engine.\n"
                "Fix the INVALID_SQL so it answers the QUESTION and resolves every VALIDATION_ERROR.\n"
                "Return ONLY ONE valid, read-only SQLite SELECT query.\n\n"
                f"SCHEMA:\n{schema_text}\n\n"
                f"QUESTION:\n{lang_lines}{self.current_question.strip()}\n\n"
                f"QUERY_PLAN:\n{plan_text}\n\n"
                f"RESOLVED_CONDITIONS:\n{resolved_text}\n\n"
                f"SEMANTIC_HINTS:\n{hints_text}\n\n"
                f"CONVERSATION_HISTORY:\n{history_text}\n\n"
                f"INVALID_SQL:\n{generated_sql}\n\n"
                f"VALIDATION_ERRORS:\n{errors_text}\n\n"
                f"{self._core_instructions()}"
            ).strip()

        return self._render_within_budget(_assemble_correction)
