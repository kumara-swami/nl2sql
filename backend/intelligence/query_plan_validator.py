from __future__ import annotations

from typing import Any

from .query_ir import (
    VALID_AGG_FUNCTIONS,
    VALID_CONDITION_OPERATORS,
    VALID_DIRECTIONS,
    VALID_LOGICAL_OPERATORS,
)
from .semantic_linker import classify_type_affinity


class QueryPlanValidator:
    """
    Validate a structured QueryIR / query plan before prompt construction and
    LLM SQL generation so invalid, ungrounded, cross-workspace, or ambiguous plans
    never reach Qwen as valid instructions.
    """

    MAX_LIMIT = 1000

    def __init__(
        self,
        schema: dict[str, Any],
        workspace_id: str | None = None,
    ):
        self.schema = schema or {}
        self.workspace_id = str(workspace_id or self.schema.get("_workspace_id") or "default")
        self.tables: dict[str, dict[str, Any]] = {
            str(k): v
            for k, v in self.schema.items()
            if isinstance(k, str) and not k.startswith("_") and isinstance(v, dict)
        }
        self._cols_by_table: dict[str, dict[str, dict[str, Any]]] = {}
        for tbl, info in self.tables.items():
            cmap: dict[str, dict[str, Any]] = {}
            for col in info.get("columns", []) or []:
                if isinstance(col, dict) and col.get("name"):
                    cmap[str(col["name"]).casefold()] = col
            self._cols_by_table[tbl] = cmap

    def _has_typed_schema(self) -> bool:
        return any(
            str(c.get("type") or c.get("data_type") or "").strip() != ""
            for cmap in self._cols_by_table.values()
            for c in cmap.values()
        )

    def _get_col(self, table: str, column: str) -> dict[str, Any] | None:
        if table and table in self._cols_by_table:
            return self._cols_by_table[table].get(column.casefold())
        # If table unspecified on a single-table plan, resolve if unique
        matches = [
            cmap[column.casefold()]
            for cmap in self._cols_by_table.values()
            if column.casefold() in cmap
        ]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def _is_numeric_col(col: dict[str, Any]) -> bool:
        aff = str(col.get("inferred_type") or classify_type_affinity(col.get("type") or col.get("data_type")))
        return aff in {"integer", "real", "numeric"}

    @staticmethod
    def _is_temporal_or_text_col(col: dict[str, Any]) -> bool:
        aff = str(col.get("inferred_type") or classify_type_affinity(col.get("type") or col.get("data_type")))
        return aff in {"temporal", "text", "unknown"}

    def validate(self, plan: dict[str, Any]) -> dict[str, Any]:
        errors: list[str] = []
        warnings: list[str] = list(plan.get("warnings") or [])
        clarification_type = plan.get("clarification_type")

        ir = plan.get("query_ir") if isinstance(plan.get("query_ir"), dict) else None
        meta = (ir.get("metadata") or {}) if ir else {}
        tbl_sec = (ir.get("tables") or {}) if ir else {}

        # 1. Workspace grounding
        plan_ws = str(meta.get("workspace_id") or plan.get("workspace_id") or self.workspace_id)
        if plan_ws != self.workspace_id:
            errors.append(
                f"Plan workspace '{plan_ws}' does not match active workspace '{self.workspace_id}'."
            )

        # 2. Table existence & workspace ownership
        req_tables = list(
            tbl_sec.get("required_tables")
            or plan.get("required_tables")
            or plan.get("tables")
            or []
        )
        inter_tables = list(tbl_sec.get("intermediate_tables") or plan.get("intermediate_tables") or [])
        for tbl in req_tables + inter_tables:
            if tbl not in self.tables:
                errors.append(f"Referenced table '{tbl}' does not exist in active workspace '{self.workspace_id}'.")
            else:
                tbl_ws = self.tables[tbl].get("workspace_id")
                if tbl_ws is not None and str(tbl_ws) != self.workspace_id:
                    errors.append(f"Table '{tbl}' belongs to workspace '{tbl_ws}', not '{self.workspace_id}'.")

        # 3. Join approval check
        join_info = plan.get("join") or {}
        if join_info.get("required_or_likely") and join_info.get("status") != "approved":
            clarification_type = clarification_type or "relationship_confirmation"
            errors.append(
                f"Multi-table query requires approved relationships (status='{join_info.get('status')}')."
            )

        # Early return if no IR attached (backward-compatible plans)
        if not ir:
            if plan.get("needs_clarification"):
                errors.extend(warnings or ["Query requires clarification."])
            return {
                "valid": len(errors) == 0,
                "requires_clarification": bool(errors and clarification_type),
                "clarification_type": clarification_type,
                "errors": list(dict.fromkeys(errors)),
                "warnings": list(dict.fromkeys(warnings)),
            }

        # 4. Clarification / conflicting-intent reasons from IR
        if meta.get("requires_clarification"):
            errors.extend(meta.get("clarification_reasons") or ["Ambiguous or unsupported query intent."])

        has_typed = self._has_typed_schema()

        # 5. Projection validation
        proj_items = (ir.get("projection") or {}).get("items") or []
        for item in proj_items:
            t = str(item.get("table") or "")
            c = str(item.get("column") or "")
            if t and t not in self.tables:
                errors.append(f"Projection table '{t}' not found in workspace schema.")
            elif c and c != "*" and self._get_col(t, c) is None:
                errors.append(f"Projection column '{t}.{c}' does not exist.")

        # 6. Aggregation & type compatibility validation
        aggs = (ir.get("aggregation") or {}).get("items") or []
        for agg in aggs:
            fn = str(agg.get("function") or "").upper()
            t = str(agg.get("table") or "")
            c = str(agg.get("column") or "")
            if fn not in VALID_AGG_FUNCTIONS:
                errors.append(f"Unsupported aggregation function '{fn}'.")
                continue
            if c == "*":
                if fn != "COUNT":
                    errors.append(f"Wildcard '*' is only allowed with COUNT, not {fn}.")
                continue
            col_meta = self._get_col(t, c)
            if col_meta is None:
                errors.append(f"Aggregation column '{t}.{c}' does not exist.")
                continue
            if fn in {"SUM", "AVG"} and has_typed and not self._is_numeric_col(col_meta):
                errors.append(
                    f"Aggregation {fn}({c}) is incompatible with non-numeric column type '{col_meta.get('type')}'."
                )

        # 7. GROUP BY & HAVING coherence
        grp = ir.get("grouping") or {}
        group_by = grp.get("group_by") or []
        having = grp.get("having") or []
        for g in group_by:
            t = str(g.get("table") or "")
            c = str(g.get("column") or "")
            if self._get_col(t, c) is None:
                errors.append(f"GROUP BY column '{t}.{c}' does not exist.")
        if having and not aggs and not group_by:
            errors.append("HAVING condition requires an aggregation or GROUP BY expression.")
        for h in having:
            fn = str(h.get("function") or "").upper()
            t = str(h.get("table") or "")
            c = str(h.get("column") or "")
            op = str(h.get("operator") or "")
            if fn not in VALID_AGG_FUNCTIONS:
                errors.append(f"Unsupported HAVING aggregate function '{fn}'.")
            if op not in VALID_CONDITION_OPERATORS:
                errors.append(f"Unsupported HAVING operator '{op}'.")
            if c != "*":
                col_meta = self._get_col(t, c)
                if col_meta is None:
                    errors.append(f"HAVING column '{t}.{c}' does not exist.")
                elif fn in {"SUM", "AVG"} and has_typed and not self._is_numeric_col(col_meta):
                    errors.append(f"HAVING {fn}({c}) requires a numeric column.")

        # 8. Nested condition tree validation
        def _validate_cond(node: Any) -> None:
            if not isinstance(node, dict):
                errors.append("Invalid condition node in query plan.")
                return
            if "logical_operator" in node:
                lop = str(node["logical_operator"]).upper()
                children = node.get("conditions") or []
                if lop not in VALID_LOGICAL_OPERATORS:
                    errors.append(f"Invalid logical operator '{lop}'.")
                if not isinstance(children, list) or not children:
                    errors.append(f"Logical group '{lop}' must contain at least one child condition.")
                    return
                for ch in children:
                    _validate_cond(ch)
                return

            op = str(node.get("operator") or "").upper()
            t = str(node.get("table") or "")
            c = str(node.get("column") or "")
            if op not in VALID_CONDITION_OPERATORS:
                errors.append(f"Unsupported filter operator '{op}'.")
            if not c:
                errors.append("Filter condition is missing a target column.")
                return
            col_meta = self._get_col(t, c)
            if col_meta is None:
                errors.append(f"Filter column '{t}.{c}' does not exist in workspace schema.")
                return

            is_num = has_typed and self._is_numeric_col(col_meta)
            if op in {"BETWEEN", "NOT BETWEEN"}:
                v1, v2 = node.get("value"), node.get("value_end")
                if v1 is None or v2 is None:
                    errors.append(f"{op} filter on '{c}' requires both lower and upper bounds.")
                elif is_num and (isinstance(v1, str) or isinstance(v2, str)):
                    errors.append(f"Numeric {op} bounds on '{c}' must be numeric.")
                elif isinstance(v1, (int, float)) and isinstance(v2, (int, float)) and v1 > v2:
                    errors.append(f"BETWEEN lower bound {v1} exceeds upper bound {v2} on '{c}'.")
            elif op in {"IN", "NOT IN"} and "subquery" not in node:
                vals = node.get("values") or []
                if not isinstance(vals, list) or not vals:
                    errors.append(f"{op} filter on '{c}' requires at least one candidate value.")
            elif op in {">", "<", ">=", "<="} and is_num:
                val = node.get("value")
                if isinstance(val, str) and not self._is_temporal_or_text_col(col_meta):
                    errors.append(f"Numeric filter on '{c}' received non-numeric literal '{val}'.")

        cond_root = ir.get("conditions")
        if cond_root is not None:
            _validate_cond(cond_root)

        # 9. Date expression validation
        date_sec = ir.get("date_expressions") or {}
        for df in date_sec.get("filters") or []:
            if df.get("invalid_reason"):
                errors.append(str(df["invalid_reason"]))
            t = str(df.get("table") or "")
            c = str(df.get("column") or "")
            if c and self._get_col(t, c) is None:
                errors.append(f"Date filter column '{t}.{c}' does not exist.")

        # 10. Ordering & LIMIT validation
        for ord_item in ir.get("ordering") or []:
            t = str(ord_item.get("table") or "")
            c = str(ord_item.get("column") or "")
            d = str(ord_item.get("direction") or "ASC").upper()
            if d not in VALID_DIRECTIONS:
                errors.append(f"Invalid ORDER BY direction '{d}'.")
            if c != "*" and self._get_col(t, c) is None:
                errors.append(f"ORDER BY column '{t}.{c}' does not exist.")

        lim = ir.get("limiting")
        if isinstance(lim, dict) and lim.get("limit") is not None:
            lval = lim.get("limit")
            if not isinstance(lval, int) or lval <= 0 or lval > self.MAX_LIMIT:
                errors.append(f"LIMIT value '{lval}' must be an integer between 1 and {self.MAX_LIMIT}.")

        # 11. Check evidence on inferred field confidence entries
        for fc in ir.get("confidence") or []:
            if fc.get("status") == "ambiguous":
                cands = ", ".join(str(x) for x in (fc.get("candidates") or []))
                clarification_type = clarification_type or "ambiguous_column"
                errors.append(f"Ambiguous mapping for '{fc.get('field_name')}': [{cands}].")

        return {
            "valid": len(errors) == 0,
            "requires_clarification": bool(errors and clarification_type is not None) or bool(meta.get("requires_clarification")),
            "clarification_type": clarification_type,
            "errors": list(dict.fromkeys(errors)),
            "warnings": list(dict.fromkeys(warnings)),
        }
