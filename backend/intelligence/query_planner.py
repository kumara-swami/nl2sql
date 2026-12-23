from __future__ import annotations

from typing import Any

from .query_plan_validator import QueryPlanValidator
from .query_understanding import QueryUnderstandingEngine
from .relationship_discovery import make_relationship_id
from .relationship_graph import WorkspaceRelationshipGraph


class QueryPlanner:
    """
    Create a conservative, inspectable multi-hop query plan backed by a
    workspace-scoped relationship graph.
    """

    DEFAULT_MAX_HOPS = 4

    def __init__(
        self,
        schema: dict[str, Any],
        relationship_graph: WorkspaceRelationshipGraph | None = None,
        max_hops: int = DEFAULT_MAX_HOPS,
    ):
        self.schema = schema or {}
        self.max_hops = max(1, int(max_hops))
        self.workspace_id = str(self.schema.get("_workspace_id") or "default")
        self.schema_fingerprint = str(self.schema.get("_schema_fingerprint") or "")
        self._explicit_graph = relationship_graph

    @staticmethod
    def _join_columns(value: Any) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, (list, tuple)):
            return ", ".join(str(item) for item in value)
        return ""

    def _declared_relationships(self) -> list[dict[str, Any]]:
        # Prefer pre-extracted declared metadata when already synchronized with registry.
        pre_declared = self.schema.get("_declared_relationships")
        if isinstance(pre_declared, list) and pre_declared:
            return [dict(r) for r in pre_declared if isinstance(r, dict)]

        declared: list[dict[str, Any]] = []
        for table_name, table_info in self.schema.items():
            if str(table_name).startswith("_") or not isinstance(table_info, dict):
                continue
            for fk in table_info.get("foreign_keys", []) or []:
                if not isinstance(fk, dict):
                    continue
                ref_table = fk.get("references_table")
                if not ref_table or ref_table not in self.schema:
                    continue
                l_cols = fk.get("column") or []
                r_cols = fk.get("references_column") or []
                l_list = [l_cols] if isinstance(l_cols, str) else [str(c) for c in l_cols]
                r_list = [r_cols] if isinstance(r_cols, str) else [str(c) for c in r_cols]
                if not l_list or len(l_list) != len(r_list):
                    continue
                rel_id = make_relationship_id(
                    self.workspace_id, str(table_name), l_list, str(ref_table), r_list
                )
                declared.append({
                    "relationship_id": rel_id,
                    "workspace_id": self.workspace_id,
                    "source_table": table_name,
                    "source_column": self._join_columns(l_list),
                    "source_columns": l_list,
                    "target_table": ref_table,
                    "target_column": self._join_columns(r_list),
                    "target_columns": r_list,
                    "left_table": table_name,
                    "left_column": self._join_columns(l_list),
                    "right_table": ref_table,
                    "right_column": self._join_columns(r_list),
                    "is_composite": len(l_list) > 1,
                    "is_self_referential": table_name == ref_table,
                    "relationship_type": "declared_foreign_key",
                    "status": "declared",
                    "confidence": "declared",
                    "confidence_score": 1.0,
                    "verified": True,
                })
        return declared

    def _build_graph(self) -> WorkspaceRelationshipGraph:
        if self._explicit_graph is not None:
            return self._explicit_graph

        table_names = [
            name
            for name, info in self.schema.items()
            if not str(name).startswith("_") and isinstance(info, dict)
        ]
        persisted = self.schema.get("_persisted_relationships")
        if isinstance(persisted, list) and persisted:
            rels = [r for r in persisted if isinstance(r, dict)]
        else:
            inferred = self.schema.get("_relationships", [])
            if not isinstance(inferred, list):
                inferred = []
            rels = self._declared_relationships() + [
                r for r in inferred if isinstance(r, dict)
            ]

        return WorkspaceRelationshipGraph(
            workspace_id=self.workspace_id,
            tables=table_names,
            relationships=rels,
            schema_fingerprint=self.schema_fingerprint,
        )

    @staticmethod
    def _select_required_tables(
        intents: list[str],
        mentioned_tables: list[str],
        mentioned_columns: list[dict[str, Any]],
        all_schema_tables: list[str],
    ) -> tuple[bool, list[str]]:
        if len(all_schema_tables) <= 1:
            return False, list(mentioned_tables or all_schema_tables)

        tables: list[str] = list(dict.fromkeys(mentioned_tables))

        # Add tables for mentioned columns only when a column uniquely belongs
        # to one table or complements an already-required table.
        col_tables: dict[str, set[str]] = {}
        for item in mentioned_columns:
            col = item.get("column")
            tbl = item.get("table")
            if col and tbl:
                col_tables.setdefault(str(col), set()).add(str(tbl))

        for _col, tbls in col_tables.items():
            if len(tbls) == 1:
                only_tbl = next(iter(tbls))
                if only_tbl not in tables:
                    tables.append(only_tbl)

        if "join" in intents and len(tables) < 2 and len(all_schema_tables) >= 2:
            # Explicit join requested without naming both tables -> inspect all tables.
            return True, list(dict.fromkeys(tables or all_schema_tables))

        if len(tables) > 1:
            return True, tables

        # Also check if mentioned columns span multiple tables with no single covering table.
        columns_by_table: dict[str, set[str]] = {}
        unique_columns = {c.get("column") for c in mentioned_columns if c.get("column") is not None}
        for item in mentioned_columns:
            t, c = item.get("table"), item.get("column")
            if t and c is not None:
                columns_by_table.setdefault(str(t), set()).add(str(c))

        if unique_columns and columns_by_table:
            covering_tables = [t for t, cols in columns_by_table.items() if unique_columns.issubset(cols)]
            if len(covering_tables) == 1 and not tables and "join" not in intents:
                return False, covering_tables
            covered_by_one = bool(covering_tables)
            if not covered_by_one:
                all_needed = list(dict.fromkeys(tables + list(columns_by_table.keys())))
                if len(all_needed) > 1:
                    return True, all_needed

        return False, tables or list(all_schema_tables)

    @staticmethod
    def _format_predicates(edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
        predicates: list[dict[str, Any]] = []
        for e in edges:
            src = e.get("source_table") or e.get("left_table")
            tgt = e.get("target_table") or e.get("right_table")
            s_cols = e.get("source_columns") or [e.get("source_column") or e.get("left_column")]
            t_cols = e.get("target_columns") or [e.get("target_column") or e.get("right_column")]
            pairs = [
                f"{src}.{sc} = {tgt}.{tc}"
                for sc, tc in zip(s_cols, t_cols)
            ]
            predicates.append({
                "relationship_id": e.get("relationship_id"),
                "source_table": src,
                "source_columns": s_cols,
                "target_table": tgt,
                "target_columns": t_cols,
                "on": " AND ".join(pairs),
                "status": e.get("status"),
            })
        return predicates

    def build_plan(self, analysis: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(analysis, dict) or "intent" not in analysis:
            raise ValueError("Question analysis with intent is required.")

        intent = analysis["intent"]
        intents = intent.get("intents", ["lookup"])
        mentioned = analysis.get("mentioned_columns", [])
        mentioned_tables = analysis.get("mentioned_tables", [])
        schema_tables = analysis.get("schema_tables") or [
            name
            for name, info in self.schema.items()
            if not str(name).startswith("_") and isinstance(info, dict)
        ]

        question = str(analysis.get("original_question") or analysis.get("normalized_question") or "")
        reference_date = analysis.get("reference_date")
        engine = QueryUnderstandingEngine(
            self.schema,
            workspace_id=self.workspace_id,
            reference_date=reference_date,
        )
        prelim_ir = (
            engine.build_ir(question=question, analysis=analysis)
            if question.strip()
            else engine.build_ir(question="", analysis=analysis)
        )

        # Include tables referenced by structured filters, dates, aggregations, or subqueries
        ir_mentioned = list(mentioned)
        for node_list in (prelim_ir.aggregations, prelim_ir.group_by, prelim_ir.having, prelim_ir.order_by):
            for item in node_list:
                tbl = getattr(item, "table", "")
                col = getattr(item, "column", "")
                if tbl and col and col != "*":
                    ir_mentioned.append({"table": tbl, "column": col})
        for df in prelim_ir.date_filters:
            if df.table and df.column:
                ir_mentioned.append({"table": df.table, "column": df.column})
        for sq in prelim_ir.subqueries:
            if sq.outer_table and sq.outer_column:
                ir_mentioned.append({"table": sq.outer_table, "column": sq.outer_column})
            if sq.inner_table and sq.inner_column:
                ir_mentioned.append({"table": sq.inner_table, "column": sq.inner_column})

        graph = self._build_graph()
        join_required, required_tables = self._select_required_tables(
            intents=intents,
            mentioned_tables=mentioned_tables,
            mentioned_columns=ir_mentioned,
            all_schema_tables=schema_tables,
        )

        # Existence subqueries referencing two distinct tables ("customers who placed at least one order")
        if any(sq.pattern in {"exists", "not_exists"} for sq in prelim_ir.subqueries):
            for tbl in schema_tables:
                if tbl not in required_tables and any(
                    tok in question.casefold()
                    for tok in (tbl.casefold(), tbl.casefold().rstrip("s"))
                ):
                    required_tables.append(tbl)
            if len(required_tables) > 1:
                join_required = True

        warnings = list(analysis.get("warnings", []))
        ambiguous_links = analysis.get("ambiguous_column_links") or []

        approved_path: list[dict[str, Any]] = []
        alternative_paths: list[list[dict[str, Any]]] = []
        intermediate_tables: list[str] = []
        pending_suggestions: list[dict[str, Any]] = []
        join_status = "not_required"
        clarification_type: str | None = prelim_ir.clarification_type

        all_candidates = list(graph.approved_edges) + list(graph.suggested_edges)

        if join_required:
            path_res = graph.find_join_paths(required_tables, max_hops=self.max_hops)
            join_status = path_res["status"]
            intermediate_tables = path_res.get("intermediate_tables", [])

            if join_status == "approved":
                approved_path = path_res["approved_path"]
            elif join_status == "ambiguous":
                alternative_paths = path_res["alternative_paths"]
                clarification_type = "ambiguous_join_path"
                warnings.append(
                    f"Multiple equally plausible JOIN paths ({len(alternative_paths)}) "
                    f"connect tables {', '.join(required_tables)}. Clarification is required."
                )
            elif join_status == "needs_confirmation":
                pending_suggestions = path_res.get("pending_suggestions", [])
                clarification_type = "relationship_confirmation"
                warnings.append(
                    "Multiple tables are required, and connecting them depends on an "
                    "inferred relationship that requires explicit user confirmation."
                )
            else:
                clarification_type = "disconnected_tables"
                warnings.append(
                    f"No approved or plausible relationship path connects tables "
                    f"({', '.join(required_tables)}) within max_hops={self.max_hops}."
                )

        # Detect multi-table parent-metric aggregation risk across 1:N joins
        multi_table_risk = False
        if approved_path and (prelim_ir.aggregations or prelim_ir.having):
            for agg in list(prelim_ir.aggregations) + list(prelim_ir.having):
                for edge in approved_path:
                    card = str(edge.get("cardinality") or "").lower()
                    parent_tbl = ""
                    if card == "many-to-one":
                        parent_tbl = str(edge.get("target_table") or "")
                    elif card == "one-to-many":
                        parent_tbl = str(edge.get("source_table") or "")
                    if parent_tbl and agg.table == parent_tbl:
                        multi_table_risk = True
                        warnings.append(
                            f"Aggregating '{parent_tbl}.{agg.column}' across a one-to-many JOIN may "
                            "multiply parent rows; pre-aggregate or use a CTE/subquery."
                        )
                        break

        if ambiguous_links and not clarification_type:
            clarification_type = "ambiguous_column"

        # Finalize IR with resolved tables, approved paths, and predicates
        formatted_preds = self._format_predicates(approved_path)
        ir = (
            engine.build_ir(
                question=question,
                analysis=analysis,
                required_tables=required_tables,
                intermediate_tables=intermediate_tables,
                approved_path=approved_path,
                join_predicates=formatted_preds,
                multi_table_risk=multi_table_risk,
            )
            if question.strip()
            else prelim_ir
        )
        if not question.strip():
            ir.required_tables = list(required_tables)
            ir.intermediate_tables = list(intermediate_tables)
            ir.approved_paths = list(approved_path)
            ir.join_predicates = formatted_preds
            ir.multi_table_aggregation_risk = multi_table_risk

        warnings.extend(ir.clarification_reasons)
        warnings = list(dict.fromkeys(warnings))

        needs_clarification = bool(
            (join_required and join_status != "approved")
            or (ambiguous_links and not mentioned)
            or ir.requires_clarification
        )

        # Relevant relationship candidates for clarification responses & API consumers
        relevant_candidates = [
            r
            for r in all_candidates
            if (
                not required_tables
                or r.get("left_table") in required_tables
                or r.get("right_table") in required_tables
            )
        ]

        planned_tables = list(dict.fromkeys(required_tables + intermediate_tables))
        table_aliases = {tbl: tbl for tbl in planned_tables}

        agg_type = (
            ir.aggregations[0].function.lower()
            if ir.aggregations
            else next(
                (
                    operation
                    for operation in ("count", "average", "sum", "minimum", "maximum")
                    if operation in intents and "ranking" not in intents
                ),
                None,
            )
        )
        if agg_type == "avg":
            agg_type = "average"
        elif agg_type == "min":
            agg_type = "minimum"
        elif agg_type == "max":
            agg_type = "maximum"

        plan = {
            "plan_version": 3,
            "workspace_id": self.workspace_id,
            "schema_fingerprint": self.schema_fingerprint,
            "question": question,
            "operation": intent.get("primary_intent", "lookup"),
            "operations": intents,
            "tables": planned_tables or schema_tables,
            "required_tables": required_tables,
            "intermediate_tables": intermediate_tables,
            "selected_columns": mentioned,
            "explicit_output_candidates": mentioned,
            "semantic_links": analysis.get("semantic_links", []),
            "ambiguous_column_links": ambiguous_links,
            "table_aliases": table_aliases,
            "join": {
                "required_or_likely": bool(join_required),
                "status": join_status,
                "approved_path": approved_path,
                "join_predicates": formatted_preds,
                "intermediate_tables": intermediate_tables,
                "alternative_paths": [
                    self._format_predicates(p) for p in alternative_paths
                ],
                "pending_suggestions": pending_suggestions,
                "relationship_candidates": pending_suggestions or relevant_candidates,
                "verified_relationships": approved_path,
                "max_hops": self.max_hops,
                "must_not_invent_key": True,
            },
            "filters": {
                "needs_filter_interpretation": ("filter" in intents and "having" not in intents) or ir.where is not None,
                "structured_conditions": ir.where.to_dict() if ir.where is not None else None,
                "date_filters": [d.to_dict() for d in ir.date_filters],
            },
            "aggregation": {
                "type": agg_type,
                "items": [a.to_dict() for a in ir.aggregations],
                "group_by": [g.to_dict() for g in ir.group_by],
                "having": [h.to_dict() for h in ir.having],
                "multi_table_risk": multi_table_risk,
            },
            "ordering": {
                "requested": "sort" in intents or "ranking" in intents or bool(ir.order_by),
                "direction_hint": intent.get("sort_direction_hint"),
                "items": [o.to_dict() for o in ir.order_by],
            },
            "limiting": ir.limit.to_dict() if ir.limit is not None else None,
            "subqueries": [s.to_dict() for s in ir.subqueries],
            "distinct": ir.distinct,
            "language_hints": intent.get("language_hints", {}),
            "needs_clarification": needs_clarification,
            "clarification_type": clarification_type,
            "warnings": warnings,
            "query_ir": ir.to_dict(),
            "sql_generation_instruction": (
                "Generate read-only SQL only from verified schema identifiers, the structured "
                "query_ir specification, and approved JOIN edges in join.approved_path / "
                "join.join_predicates. Preserve AND/OR nesting, BETWEEN/IN/LIKE/NULL filters, "
                "GROUP BY, HAVING, ORDER BY, LIMIT, and never use unapproved relationships."
            ),
        }

        plan_validation = QueryPlanValidator(self.schema, workspace_id=self.workspace_id).validate(plan)
        plan["plan_validation"] = plan_validation
        if not plan_validation["valid"] and not plan["needs_clarification"]:
            plan["needs_clarification"] = True
            plan["clarification_type"] = plan_validation.get("clarification_type") or "plan_validation_failed"
            plan["warnings"] = list(dict.fromkeys(plan["warnings"] + plan_validation["errors"]))

        return plan

    def build_plan_from_ir(self, ir: Any) -> dict[str, Any]:
        """
        Revalidate and compile a structured QueryPlan v3 directly from an
        authoritative conversational QueryIR (re-checking live relationships).
        """
        from .query_ir import QueryIR as _QueryIR

        ir_obj = ir if isinstance(ir, _QueryIR) else _QueryIR.from_dict(ir)
        schema_tables = [
            name
            for name, info in self.schema.items()
            if not str(name).startswith("_") and isinstance(info, dict)
        ]
        required_tables = [t for t in ir_obj.required_tables if t in schema_tables] or list(ir_obj.required_tables)
        join_required = len(required_tables) > 1 or bool(ir_obj.approved_paths) or ("join" in ir_obj.intents)

        graph = self._build_graph()
        approved_path: list[dict[str, Any]] = []
        alternative_paths: list[list[dict[str, Any]]] = []
        intermediate_tables: list[str] = list(ir_obj.intermediate_tables)
        pending_suggestions: list[dict[str, Any]] = []
        join_status = "not_required"
        clarification_type = ir_obj.clarification_type
        warnings = list(ir_obj.warnings)

        if join_required and required_tables:
            path_res = graph.find_join_paths(required_tables, max_hops=self.max_hops)
            join_status = path_res["status"]
            intermediate_tables = path_res.get("intermediate_tables", [])
            if join_status == "approved":
                approved_path = path_res["approved_path"]
            elif join_status == "ambiguous":
                alternative_paths = path_res["alternative_paths"]
                clarification_type = "ambiguous_join_path"
                warnings.append("Multiple equally plausible JOIN paths exist; clarification required.")
            elif join_status == "needs_confirmation":
                pending_suggestions = path_res.get("pending_suggestions", [])
                clarification_type = "relationship_confirmation"
                warnings.append("Multi-table JOIN requires explicit relationship confirmation.")
            else:
                clarification_type = "disconnected_tables"
                warnings.append("No approved relationship connects the requested tables.")

        formatted_preds = self._format_predicates(approved_path)
        ir_obj.intermediate_tables = list(intermediate_tables)
        ir_obj.approved_paths = list(approved_path)
        ir_obj.join_predicates = formatted_preds

        planned_tables = list(dict.fromkeys(required_tables + intermediate_tables))
        mentioned_cols = [
            {"table": p.table or (required_tables[0] if len(required_tables) == 1 else ""), "column": p.column}
            for p in ir_obj.projection
            if p.column and p.column != "*"
        ]

        agg_type = None
        if ir_obj.aggregations:
            fn = ir_obj.aggregations[0].function.lower()
            agg_type = {"avg": "average", "min": "minimum", "max": "maximum"}.get(fn, fn)

        all_candidates = list(graph.approved_edges) + list(graph.suggested_edges)
        relevant_candidates = [
            r
            for r in all_candidates
            if not required_tables or r.get("left_table") in required_tables or r.get("right_table") in required_tables
        ]

        needs_clarification = bool((join_required and join_status != "approved") or ir_obj.requires_clarification)
        if ir_obj.requires_clarification:
            warnings.extend(ir_obj.clarification_reasons)
        warnings = list(dict.fromkeys(warnings))

        intents_set = set(ir_obj.intents)
        plan = {
            "plan_version": 3,
            "workspace_id": self.workspace_id,
            "schema_fingerprint": self.schema_fingerprint,
            "question": ir_obj.original_question,
            "operation": ir_obj.primary_intent or "lookup",
            "operations": list(ir_obj.intents),
            "tables": planned_tables or schema_tables,
            "required_tables": required_tables,
            "intermediate_tables": intermediate_tables,
            "selected_columns": mentioned_cols,
            "explicit_output_candidates": mentioned_cols,
            "semantic_links": [],
            "ambiguous_column_links": [],
            "table_aliases": {t: t for t in planned_tables},
            "join": {
                "required_or_likely": bool(join_required),
                "status": join_status,
                "approved_path": approved_path,
                "join_predicates": formatted_preds,
                "intermediate_tables": intermediate_tables,
                "alternative_paths": [self._format_predicates(p) for p in alternative_paths],
                "pending_suggestions": pending_suggestions,
                "relationship_candidates": pending_suggestions or relevant_candidates,
                "verified_relationships": approved_path,
                "max_hops": self.max_hops,
                "must_not_invent_key": True,
            },
            "filters": {
                "needs_filter_interpretation": ir_obj.where is not None,
                "structured_conditions": ir_obj.where.to_dict() if ir_obj.where is not None else None,
                "date_filters": [d.to_dict() for d in ir_obj.date_filters],
            },
            "aggregation": {
                "type": agg_type,
                "items": [a.to_dict() for a in ir_obj.aggregations],
                "group_by": [g.to_dict() for g in ir_obj.group_by],
                "having": [h.to_dict() for h in ir_obj.having],
                "multi_table_risk": ir_obj.multi_table_aggregation_risk,
            },
            "ordering": {
                "requested": bool(ir_obj.order_by) or "sort" in intents_set or "ranking" in intents_set,
                "direction_hint": ir_obj.order_by[0].direction if ir_obj.order_by else None,
                "items": [o.to_dict() for o in ir_obj.order_by],
            },
            "limiting": ir_obj.limit.to_dict() if ir_obj.limit is not None else None,
            "subqueries": [s.to_dict() for s in ir_obj.subqueries],
            "distinct": ir_obj.distinct,
            "language_hints": {},
            "needs_clarification": needs_clarification,
            "clarification_type": clarification_type,
            "warnings": warnings,
            "query_ir": ir_obj.to_dict(),
            "sql_generation_instruction": (
                "Generate read-only SQL matching every constraint in the authoritative conversational "
                "query_ir (filters, projections, aggregations, grouping, ordering, limit, approved joins)."
            ),
        }

        plan_validation = QueryPlanValidator(self.schema, workspace_id=self.workspace_id).validate(plan)
        plan["plan_validation"] = plan_validation
        if not plan_validation["valid"] and not plan["needs_clarification"]:
            plan["needs_clarification"] = True
            plan["clarification_type"] = plan_validation.get("clarification_type") or "plan_validation_failed"
            plan["warnings"] = list(dict.fromkeys(plan["warnings"] + plan_validation["errors"]))

        return plan
