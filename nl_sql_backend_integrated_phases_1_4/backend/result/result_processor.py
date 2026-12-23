import re


class ResultProcessor:

    def __init__(self, execution_result: dict, generated_sql: str = ""):
        self.execution_result = execution_result
        self.generated_sql = generated_sql or ""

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
        # 4. Single value result
        # Example:
        #
        # SELECT COUNT(*) AS total_students
        # FROM dataset;
        #
        # Result:
        # 395
        # ---------------------------------------------------------
        if self._is_single_value(columns, rows):
            return {
                "success": True,
                "result_type": "single_value",
                "columns": columns,
                "rows": rows,
                "row_count": row_count,
                "metadata": self._build_metadata(
                    columns,
                    rows
                ),
                "message": (
                    "The query returned a single value."
                )
            }

        # ---------------------------------------------------------
        # 5. Ranking result
        #
        # IMPORTANT:
        # Ranking detection is based on SQL structure.
        #
        # Example:
        #
        # SELECT *
        # FROM dataset
        # ORDER BY absences DESC
        # LIMIT 10;
        #
        # This should be "ranking".
        #
        # Whereas:
        #
        # SELECT *
        # FROM dataset
        # LIMIT 10;
        #
        # should be "table".
        # ---------------------------------------------------------
        if self._is_ranking_result():
            return {
                "success": True,
                "result_type": "ranking",
                "columns": columns,
                "rows": rows,
                "row_count": row_count,
                "metadata": self._build_metadata(
                    columns,
                    rows
                ),
                "message": (
                    "The query returned ordered ranking data."
                )
            }

        # ---------------------------------------------------------
        # 6. Grouped / aggregated result
        #
        # Example:
        #
        # SELECT gender, COUNT(*) AS student_count
        # FROM dataset
        # GROUP BY gender;
        # ---------------------------------------------------------
        if self._is_grouped_result():
            return {
                "success": True,
                "result_type": "grouped",
                "columns": columns,
                "rows": rows,
                "row_count": row_count,
                "metadata": self._build_metadata(
                    columns,
                    rows
                ),
                "message": (
                    "The query returned grouped or "
                    "aggregated data."
                )
            }

        # ---------------------------------------------------------
        # 7. Default tabular result
        # ---------------------------------------------------------
        return {
            "success": True,
            "result_type": "table",
            "columns": columns,
            "rows": rows,
            "row_count": row_count,
            "metadata": self._build_metadata(
                columns,
                rows
            ),
            "message": (
                "The query returned tabular data."
            )
        }

    # =============================================================
    # SINGLE VALUE DETECTION
    # =============================================================

    def _is_single_value(self, columns, rows):

        if len(rows) != 1:
            return False

        if len(columns) != 1:
            return False

        return True

    # =============================================================
    # RANKING DETECTION
    # =============================================================

    def _is_ranking_result(self):

        sql = self.generated_sql.strip().lower()

        if not sql:
            return False

        # Remove extra whitespace
        normalized_sql = re.sub(
            r"\s+",
            " ",
            sql
        )

        # ---------------------------------------------------------
        # Ranking requires:
        #
        # 1. ORDER BY
        # 2. LIMIT
        #
        # This prevents:
        #
        # SELECT * FROM dataset LIMIT 10;
        #
        # from being classified as ranking.
        # ---------------------------------------------------------

        has_order_by = bool(
            re.search(
                r"\border\s+by\b",
                normalized_sql
            )
        )

        has_limit = bool(
            re.search(
                r"\blimit\s+\d+",
                normalized_sql
            )
        )

        if has_order_by and has_limit:
            return True

        return False

    # =============================================================
    # GROUPED RESULT DETECTION
    # =============================================================

    def _is_grouped_result(self):

        sql = self.generated_sql.strip().lower()

        if not sql:
            return False

        normalized_sql = re.sub(
            r"\s+",
            " ",
            sql
        )

        # ---------------------------------------------------------
        # GROUP BY is the strongest indicator of grouped data.
        # ---------------------------------------------------------

        if re.search(
            r"\bgroup\s+by\b",
            normalized_sql
        ):
            return True

        # ---------------------------------------------------------
        # Also detect common aggregate functions.
        #
        # Examples:
        # COUNT()
        # AVG()
        # SUM()
        # MIN()
        # MAX()
        #
        # But only classify as grouped when there is more than
        # one returned row.
        # ---------------------------------------------------------

        aggregate_pattern = (
            r"\b(count|avg|average|sum|min|max)\s*\("
        )

        if re.search(
            aggregate_pattern,
            normalized_sql
        ):
            return True

        return False

    # =============================================================
    # METADATA
    # =============================================================

    def _build_metadata(self, columns, rows):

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
            "columns": column_metadata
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