import re
import sqlglot
from sqlglot import exp


class ResultProcessor:

    def __init__(self, execution_result: dict, generated_sql: str = "", query_plan: dict | None = None):
        self.execution_result = execution_result
        self.generated_sql = generated_sql or ""
        self.query_plan = query_plan or {}

    def process(self):

        # ---------------------------------------------------------
        # 1. Handle query execution failure
        # ---------------------------------------------------------
        if not self.execution_result.get("success", False):
            return {
                "success": False,
                "result_type": "error",
                "columns": [],
                "rows": [],
                "row_count": 0,
                "metadata": {},
                "message": self.execution_result.get(
                    "error",
                    "Query execution failed."
                )
            }

        # ---------------------------------------------------------
        # 2. Get execution result information
        # ---------------------------------------------------------
        columns = self.execution_result.get("columns", [])
        rows = self.execution_result.get("rows", [])
        row_count = self.execution_result.get(
            "row_count",
            len(rows)
        )

        # ---------------------------------------------------------
        # 3. Empty result
        # ---------------------------------------------------------
        if row_count == 0:
            return {
                "success": True,
                "result_type": "empty",
                "columns": columns,
                "rows": rows,
                "row_count": 0,
                "metadata": self._build_metadata(
                    columns,
                    rows
                ),
                "message": (
                    "The query executed successfully, but no "
                    "matching records were found."
                )
            }

        # ---------------------------------------------------------
        # 4. Single scalar aggregate vs multi-aggregate / lookup
        # ---------------------------------------------------------
        sql_info = self._analyze_sql_structure()
        is_null_only = bool(rows) and all(
            all(row.get(c) is None for c in columns)
            for row in rows
        )
        truncated = bool(self.execution_result.get("truncated", False))

        if self._is_single_value(columns, rows, sql_info):
            meta = self._build_metadata(columns, rows, sql_info, is_null_only=is_null_only, truncated=truncated)
            return {
                "success": True,
                "result_type": "single_value",
                "columns": columns,
                "rows": rows,
                "row_count": row_count,
                "metadata": meta,
                "message": (
                    "The query returned a null aggregate result."
                    if is_null_only
                    else "The query returned a single aggregate value."
                ),
            }

        if len(rows) == 1 and sql_info["has_aggregation"] and not sql_info["has_group_by"]:
            meta = self._build_metadata(columns, rows, sql_info, is_null_only=is_null_only, truncated=truncated)
            meta["result_classification"] = "multi_aggregate"
            return {
                "success": True,
                "result_type": "grouped",
                "columns": columns,
                "rows": rows,
                "row_count": row_count,
                "metadata": meta,
                "message": "The query returned multiple aggregate values.",
            }

        # ---------------------------------------------------------
        # 5. Ranking result (requires ORDER BY + LIMIT in SQL/plan)
        # ---------------------------------------------------------
        if self._is_ranking_result(sql_info):
            meta = self._build_metadata(columns, rows, sql_info, is_null_only=is_null_only, truncated=truncated)
            meta["result_classification"] = "ranking"
            return {
                "success": True,
                "result_type": "ranking",
                "columns": columns,
                "rows": rows,
                "row_count": row_count,
                "metadata": meta,
                "message": "The query returned ordered ranking data.",
            }

        # ---------------------------------------------------------
        # 6. Grouped / aggregated result
        # ---------------------------------------------------------
        if self._is_grouped_result(sql_info):
            meta = self._build_metadata(columns, rows, sql_info, is_null_only=is_null_only, truncated=truncated)
            meta["result_classification"] = "grouped"
            return {
                "success": True,
                "result_type": "grouped",
                "columns": columns,
                "rows": rows,
                "row_count": row_count,
                "metadata": meta,
                "message": "The query returned grouped or aggregated data.",
            }

        # ---------------------------------------------------------
        # 7. Default tabular result
        # ---------------------------------------------------------
        meta = self._build_metadata(columns, rows, sql_info, is_null_only=is_null_only, truncated=truncated)
        meta["result_classification"] = "null_only" if is_null_only else ("truncated" if truncated else "table")
        return {
            "success": True,
            "result_type": "table",
            "columns": columns,
            "rows": rows,
            "row_count": row_count,
            "metadata": meta,
            "message": "The query returned tabular data.",
        }

    def _analyze_sql_structure(self) -> dict:
        info = {
            "has_aggregation": False,
            "has_group_by": False,
            "has_having": False,
            "has_order_by": False,
            "order_directions": [],
            "has_limit": False,
            "limit_value": None,
        }
        sql = self.generated_sql.strip()
        if not sql:
            return info
        try:
            parsed = sqlglot.parse_one(sql, read="sqlite")
            if isinstance(parsed, exp.Select):
                agg_classes = (exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)
                info["has_aggregation"] = any(
                    any(isinstance(node, agg_classes) for node in sel_expr.walk())
                    for sel_expr in parsed.expressions
                )
                info["has_group_by"] = isinstance(parsed.args.get("group"), exp.Group)
                info["has_having"] = isinstance(parsed.args.get("having"), exp.Having)
                order_node = parsed.args.get("order")
                if isinstance(order_node, exp.Order) and order_node.expressions:
                    info["has_order_by"] = True
                    info["order_directions"] = [
                        "DESC" if o.args.get("desc") else "ASC"
                        for o in order_node.expressions
                    ]
                lim_node = parsed.args.get("limit")
                if isinstance(lim_node, exp.Limit):
                    info["has_limit"] = True
                    if isinstance(lim_node.expression, exp.Literal):
                        try:
                            info["limit_value"] = int(lim_node.expression.this)
                        except Exception:
                            pass
                return info
        except Exception:
            pass

        norm = re.sub(r"\s+", " ", sql.lower())
        info["has_aggregation"] = bool(re.search(r"\b(count|avg|average|sum|min|max)\s*\(", norm))
        info["has_group_by"] = bool(re.search(r"\bgroup\s+by\b", norm))
        info["has_having"] = bool(re.search(r"\bhaving\b", norm))
        info["has_order_by"] = bool(re.search(r"\border\s+by\b", norm))
        info["has_limit"] = bool(re.search(r"\blimit\s+\d+", norm))
        return info

    # =============================================================
    # SINGLE VALUE DETECTION
    # =============================================================

    def _is_single_value(self, columns, rows, sql_info: dict | None = None):
        if len(rows) != 1 or len(columns) != 1:
            return False
        info = sql_info if sql_info is not None else self._analyze_sql_structure()
        if info["has_aggregation"] and not info["has_group_by"]:
            return True
        plan_agg = (self.query_plan.get("aggregation") or {}).get("items") or []
        plan_gb = (self.query_plan.get("aggregation") or {}).get("group_by") or []
        if plan_agg and not plan_gb:
            return True
        # Legacy compatibility if neither SQL nor plan metadata is supplied at all
        if not self.generated_sql.strip() and not self.query_plan:
            return True
        return False

    # =============================================================
    # RANKING DETECTION
    # =============================================================

    def _is_ranking_result(self, sql_info: dict | None = None):
        info = sql_info if sql_info is not None else self._analyze_sql_structure()
        return bool(info["has_order_by"] and info["has_limit"])

    # =============================================================
    # GROUPED RESULT DETECTION
    # =============================================================

    def _is_grouped_result(self, sql_info: dict | None = None):
        info = sql_info if sql_info is not None else self._analyze_sql_structure()
        return bool(info["has_group_by"] or info["has_aggregation"])

    # =============================================================
    # METADATA
    # =============================================================

    def _build_metadata(
        self,
        columns,
        rows,
        sql_info: dict | None = None,
        is_null_only: bool = False,
        truncated: bool = False,
    ):
        info = sql_info if sql_info is not None else self._analyze_sql_structure()
        column_metadata = {}

        for column in columns:

            values = [
                row.get(column)
                for row in rows
            ]

            column_metadata[column] = {
                "data_type": self._detect_data_type(
                    values
                ),
                "numeric": all(
                    self._is_numeric(value)
                    for value in values
                    if value is not None
                ),
                "null_count": sum(
                    1
                    for value in values
                    if value is None
                ),
                "unique_values": self._count_unique_values(
                    values
                )
            }

        return {
            "column_count": len(columns),
            "row_count": len(rows),
            "columns": column_metadata,
            "has_aggregation": info["has_aggregation"],
            "has_group_by": info["has_group_by"],
            "has_having": info["has_having"],
            "has_order_by": info["has_order_by"],
            "order_directions": info["order_directions"],
            "has_limit": info["has_limit"],
            "limit_value": info["limit_value"],
            "is_null_only": is_null_only,
            "is_truncated": truncated,
            "result_classification": (
                "single_value"
                if self._is_single_value(columns, rows, info)
                else ("ranking" if self._is_ranking_result(info) else ("grouped" if self._is_grouped_result(info) else "table"))
            ),
        }

    # =============================================================
    # DATA TYPE DETECTION
    # =============================================================

    def _detect_data_type(self, values):

        non_null_values = [
            value
            for value in values
            if value is not None
        ]

        if not non_null_values:
            return "null"

        if all(
            isinstance(value, bool)
            for value in non_null_values
        ):
            return "boolean"

        if all(
            self._is_integer(value)
            for value in non_null_values
        ):
            return "integer"

        if all(
            self._is_numeric(value)
            for value in non_null_values
        ):
            return "numeric"

        return "text"

    # =============================================================
    # NUMERIC DETECTION
    # =============================================================

    def _is_numeric(self, value):

        if value is None:
            return False

        if isinstance(value, bool):
            return False

        if isinstance(value, (int, float)):
            return True

        try:
            float(value)
            return True

        except (ValueError, TypeError):
            return False

    # =============================================================
    # INTEGER DETECTION
    # =============================================================

    def _is_integer(self, value):

        if value is None:
            return False

        if isinstance(value, bool):
            return False

        if isinstance(value, int):
            return True

        if isinstance(value, float):
            return value.is_integer()

        return False

    # =============================================================
    # UNIQUE VALUE COUNT
    # =============================================================

    def _count_unique_values(self, values):

        unique_values = set()

        for value in values:

            try:
                unique_values.add(value)

            except TypeError:
                unique_values.add(
                    str(value)
                )

        return len(unique_values)