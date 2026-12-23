import re
import sqlglot
from sqlglot import exp


class ContextResolver:
    """
    Resolves conversational references by combining:
    - Previous generated SQL
    - Current natural-language question
    - Current database schema
    - Semantic hints

    Dataset-agnostic implementation.
    """

    def __init__(
        self,
        current_question: str,
        previous_context=None,
        schema=None,
        semantic_hints=None
    ):
        self.current_question = (
            current_question.strip()
            if current_question
            else ""
        )
        self.previous_context = previous_context or []
        self.schema = schema or {}
        self.semantic_hints = semantic_hints or []

    def resolve(self):
        if not self.current_question:
            return self._build_response(
                is_follow_up=False,
                resolved_query="",
                previous_sql="",
                preserved_conditions=[],
                current_conditions=[],
                merged_conditions=[],
                resolution_type="empty"
            )

        previous_sql = self._get_previous_sql()

        if not previous_sql:
            current_conditions = self._extract_current_conditions()
            return self._build_response(
                is_follow_up=False,
                resolved_query=self.current_question,
                previous_sql="",
                preserved_conditions=[],
                current_conditions=current_conditions,
                merged_conditions=current_conditions,
                resolution_type="independent"
            )

        if self._is_explicit_reset():
            current_conditions = self._extract_current_conditions()
            return self._build_response(
                is_follow_up=False,
                resolved_query=self.current_question,
                previous_sql=previous_sql,
                preserved_conditions=[],
                current_conditions=current_conditions,
                merged_conditions=current_conditions,
                resolution_type="reset"
            )

        if not self._is_reference_to_previous_context():
            current_conditions = self._extract_current_conditions()
            return self._build_response(
                is_follow_up=False,
                resolved_query=self.current_question,
                previous_sql=previous_sql,
                preserved_conditions=[],
                current_conditions=current_conditions,
                merged_conditions=current_conditions,
                resolution_type="independent"
            )

        previous_conditions = self._extract_where_conditions(
            previous_sql
        )

        current_conditions = self._extract_current_conditions()

        merged_conditions = self._merge_conditions(
            previous_conditions,
            current_conditions
        )

        resolved_query = self._build_resolved_query(
            merged_conditions
        )

        return self._build_response(
            is_follow_up=True,
            resolved_query=resolved_query,
            previous_sql=previous_sql,
            preserved_conditions=previous_conditions,
            current_conditions=current_conditions,
            merged_conditions=merged_conditions,
            resolution_type="contextual"
        )

    @staticmethod
    def _build_response(
        is_follow_up,
        resolved_query,
        previous_sql,
        preserved_conditions,
        current_conditions,
        merged_conditions,
        resolution_type
    ):
        return {
            "is_follow_up": is_follow_up,
            "resolved_query": resolved_query,
            "previous_sql": previous_sql,
            "preserved_conditions": preserved_conditions,
            "current_conditions": current_conditions,
            "merged_conditions": merged_conditions,
            "resolution_type": resolution_type
        }

    def _get_previous_sql(self):
        for item in reversed(self.previous_context):
            if not isinstance(item, dict):
                continue

            generated_sql = item.get("generated_sql", "")

            if generated_sql:
                return generated_sql.strip()

        return ""

    def _is_reference_to_previous_context(self):
        question = self.current_question.casefold().strip()

        reference_patterns = [
            r"\bthem\b",
            r"\bthey\b",
            r"\btheir\b",
            r"\bthose\b",
            r"\bthese\b",
            r"\bprevious\b",
            r"\babove\b",
            r"\bsame\b",
            r"^how many of\b",
            r"^what are their\b",
            r"^what is their\b",
            r"^show their\b",
            r"^list their\b",
            r"^show them\b",
            r"^list them\b",
            r"^count them\b",
            r"^calculate their\b",
            r"^which of them\b",
            r"^what about\b",
            r"^and how many\b",
            r"^and what\b",
            r"^also show\b",
            r"^also list\b",
            r"^actually\b",
            r"\binstead\b",
            r"\brather\b",
            r"^now show\b",
            r"^now list\b"
        ]

        return any(
            re.search(pattern, question, re.IGNORECASE)
            for pattern in reference_patterns
        )

    def _is_explicit_reset(self):
        question = self.current_question.casefold().strip()

        reset_patterns = [
            r"^\s*start\s+over\b",
            r"^\s*from\s+the\s+beginning\b",
            r"^\s*ignore\s+(?:the\s+)?previous\s+"
            r"(?:query|question|filters?|results?)\b",
            r"^\s*forget\s+(?:the\s+)?previous\s+"
            r"(?:query|question|filters?|results?)\b",
            r"\beveryone\b",
            r"\bevery record\b",
            r"\bevery row\b",
            r"\bthe entire dataset\b",
            r"\bwhole dataset\b",
            r"\bcomplete dataset\b",
            r"\ball records\b"
        ]

        return any(
            re.search(pattern, question, re.IGNORECASE)
            for pattern in reset_patterns
        )

    def _extract_where_conditions(self, sql):
        if not sql:
            return []

        try:
            parsed = sqlglot.parse_one(sql.strip(), read="sqlite")
        except Exception:
            return []

        if not isinstance(parsed, exp.Select):
            return []

        where_node = parsed.args.get("where")
        if not isinstance(where_node, exp.Where) or where_node.this is None:
            return []

        conjuncts = []

        def _collect_top_and(expr: exp.Expression):
            if isinstance(expr, exp.And):
                _collect_top_and(expr.left)
                _collect_top_and(expr.right)
            elif expr is not None:
                conjuncts.append(expr.sql(dialect="sqlite"))

        _collect_top_and(where_node.this)
        return [c.strip() for c in conjuncts if c and c.strip()]

    def _extract_current_conditions(self):
        """
        Convert semantic hints into SQL conditions.

        If no hints are available, infer an explicit numeric comparison
        using the current question, previous SQL, and uploaded schema.
        """
        conditions = []

        for hint in self.semantic_hints:
            if not isinstance(hint, dict):
                continue

            column = hint.get("column")
            operator = hint.get("operator", "=")
            value = hint.get("value")

            if not isinstance(column, str) or not column:
                continue

            if value is None:
                continue

            if operator not in {
                "=", "!=", "<>", ">", "<", ">=", "<=", "LIKE", "IN"
            }:
                continue

            quoted_column = self._quote_identifier(column)

            if isinstance(value, bool):
                sql_value = "1" if value else "0"
            elif isinstance(value, (int, float)):
                sql_value = str(value)
            else:
                escaped_value = str(value).replace("'", "''")
                sql_value = f"'{escaped_value}'"

            conditions.append(
                f"{quoted_column} {operator} {sql_value}"
            )

        if not conditions:
            conditions.extend(
                self._infer_numeric_replacement()
            )

        return self._remove_duplicate_conditions(conditions)

    def _infer_numeric_replacement(self):
        """
        Infer numeric comparisons using the active dataset schema.

        Examples:
        - "older than 16" -> AGE > 16
        - "younger than 18" -> AGE < 18
        - "at least 50" -> a suitable numeric column >= 50

        Age-related language prefers a uniquely identifiable age column.
        Otherwise, the resolver uses an unambiguous numeric column from
        the previous filters or the only numeric column in the schema.
        It does not guess when multiple candidates remain.
        """
        question = re.sub(
            r"\s+",
            " ",
            self.current_question.casefold()
        ).strip()

        comparison_patterns = [
            (
                r"\b(?:younger|less|lower|smaller|below)\s+than\s+"
                r"(-?\d+(?:\.\d+)?)\b",
                "<"
            ),
            (
                r"\b(?:older|greater|higher|larger|above)\s+than\s+"
                r"(-?\d+(?:\.\d+)?)\b",
                ">"
            ),
            (
                r"\b(?:at\s+least|no\s+less\s+than|minimum(?:\s+of)?)\s+"
                r"(-?\d+(?:\.\d+)?)\b",
                ">="
            ),
            (
                r"\b(?:at\s+most|no\s+more\s+than|maximum(?:\s+of)?)\s+"
                r"(-?\d+(?:\.\d+)?)\b",
                "<="
            )
        ]

        matched_operator = None
        matched_value = None

        for pattern, operator in comparison_patterns:
            match = re.search(
                pattern,
                question,
                re.IGNORECASE
            )

            if match:
                matched_operator = operator
                matched_value = float(match.group(1))

                if matched_value.is_integer():
                    matched_value = int(matched_value)

                break

        if matched_operator is None:
            return []

        # Find numeric columns using the active schema.
        numeric_columns = []

        for item in self._get_schema_columns():
            name = (
                item.get("name")
                or item.get("column_name")
                or item.get("column")
            )

            if (
                isinstance(name, str)
                and name.strip()
                and self._is_numeric_schema_column(name)
            ):
                if name not in numeric_columns:
                    numeric_columns.append(name)

        if not numeric_columns:
            return []

        # "Older" and "younger" refer to age when an age column exists.
        age_language = bool(
            re.search(
                r"\b(?:older|younger|age|aged)\b",
                question
            )
        )

        if age_language:
            age_columns = [
                column
                for column in numeric_columns
                if re.search(
                    r"\b(?:age|aged|years?\s*old)\b",
                    re.sub(
                        r"[^a-z0-9]+",
                        " ",
                        column.casefold()
                    )
                )
                or re.search(
                    r"(?:^|[_\s])age(?:$|[_\s])",
                    column.casefold()
                )
            ]

            if len(age_columns) == 1:
                column = age_columns[0]

                return [
                    f"{self._quote_identifier(column)} "
                    f"{matched_operator} {matched_value}"
                ]

            if len(age_columns) > 1:
                return []

        # If no age-specific column exists, inspect prior WHERE filters.
        previous_conditions = self._extract_where_conditions(
            self._get_previous_sql()
        )

        candidate_columns = []

        for condition in previous_conditions:
            column = self._extract_column_from_condition(condition)

            if not column:
                continue

            matches = [
                item
                for item in numeric_columns
                if item.casefold() == column.casefold()
            ]

            if len(matches) == 1 and matches[0] not in candidate_columns:
                candidate_columns.append(matches[0])

        if len(candidate_columns) == 1:
            column = candidate_columns[0]

        elif len(candidate_columns) > 1:
            return []

        elif len(numeric_columns) == 1:
            column = numeric_columns[0]

        else:
            # Multiple numeric columns and no reliable semantic match:
            # avoid silently filtering the wrong column.
            return []

        return [
            f"{self._quote_identifier(column)} "
            f"{matched_operator} {matched_value}"
        ]

    def _get_schema_columns(self):
        """
        Read column metadata from the application's schema.

        Supports a schema containing a table with a columns list,
        as well as a schema wrapped in a 'schema' key.
        """
        schema = self.schema

        if not isinstance(schema, dict):
            return []

        if isinstance(schema.get("schema"), dict):
            schema = schema["schema"]

        if isinstance(schema.get("columns"), list):
            columns = schema["columns"]
        else:
            columns = []

            for table_info in schema.values():
                if not isinstance(table_info, dict):
                    continue

                table_columns = table_info.get("columns")

                if isinstance(table_columns, list):
                    columns.extend(table_columns)

        return [
            column
            for column in columns
            if isinstance(column, dict)
        ]

    def _is_numeric_schema_column(self, column):
        """
        Determine whether a column is numeric using schema metadata.
        Supports INTEGER, BIGINT, REAL, FLOAT, DECIMAL and NUMERIC.
        """
        numeric_markers = (
            "int",
            "float",
            "double",
            "decimal",
            "numeric",
            "real"
        )

        for item in self._get_schema_columns():
            name = (
                item.get("name")
                or item.get("column_name")
                or item.get("column")
            )

            if not isinstance(name, str):
                continue

            if name.casefold() != column.casefold():
                continue

            data_type = str(
                item.get("type")
                or item.get("data_type")
                or item.get("dtype")
                or ""
            ).casefold()

            return any(
                marker in data_type
                for marker in numeric_markers
            )

        return False

    @staticmethod
    def _quote_identifier(identifier):
        escaped_identifier = identifier.replace('"', '""')
        return f'"{escaped_identifier}"'

    @staticmethod
    def _parse_condition_signature(condition: str) -> tuple[str | None, str | None]:
        if not condition:
            return None, None
        try:
            node = sqlglot.parse_one(condition, read="sqlite")
        except Exception:
            return None, None
        # Do not extract a single column from compound OR/AND expressions or BETWEEN/IN unless atomic
        if isinstance(node, exp.Paren):
            node = node.this
        if isinstance(node, (exp.Or, exp.And)):
            return None, None
        if isinstance(node, (exp.GT, exp.GTE)):
            col = node.this
            return (col.name if isinstance(col, exp.Column) else None), "LOWER_BOUND"
        if isinstance(node, (exp.LT, exp.LTE)):
            col = node.this
            return (col.name if isinstance(col, exp.Column) else None), "UPPER_BOUND"
        if isinstance(node, (exp.EQ, exp.NEQ, exp.Like, exp.In, exp.Between, exp.Is)):
            col = node.this
            return (col.name if isinstance(col, exp.Column) else None), type(node).__name__.upper()
        return None, None

    def _merge_conditions(
        self,
        previous_conditions,
        current_conditions
    ):
        """
        Preserve existing filters and incorporate new filters using AST signatures.

        A new condition on an existing column replaces only a compatible
        predicate family (e.g., = replaces =, >= replaces >/>=), preserving
        distinct range bounds (e.g., age > 20 and age < 60) and OR groups.
        """
        merged = list(previous_conditions)

        for current_condition in current_conditions:
            current_column, current_family = self._parse_condition_signature(
                current_condition
            )

            replaced = False

            if current_column:
                updated = []

                for previous_condition in merged:
                    previous_column, previous_family = self._parse_condition_signature(
                        previous_condition
                    )

                    if (
                        previous_column
                        and previous_column.casefold()
                        == current_column.casefold()
                        and (
                            previous_family == current_family
                            or (previous_family in {"EQ", "NEQ"} and current_family in {"EQ", "NEQ"})
                        )
                    ):
                        updated.append(current_condition)
                        replaced = True
                    else:
                        updated.append(previous_condition)

                merged = updated

            if not replaced:
                merged.append(current_condition)

        return self._remove_duplicate_conditions(merged)

    def _extract_column_from_condition(self, condition):
        col, _ = self._parse_condition_signature(condition)
        if col is not None:
            return col
        return None

    def _remove_duplicate_conditions(self, conditions):
        unique = []
        seen = set()

        for condition in conditions:
            normalized = re.sub(
                r"\s+",
                " ",
                condition.strip()
            ).casefold()

            if normalized not in seen:
                seen.add(normalized)
                unique.append(condition)

        return unique

    def _build_resolved_query(self, merged_conditions):
        if not merged_conditions:
            return self.current_question

        conditions_text = "\n".join(
            f"- {condition}"
            for condition in merged_conditions
        )

        return (
            "Current user question:\n"
            f"{self.current_question}\n\n"
            "Resolved conversational constraints:\n"
            f"{conditions_text}\n\n"
            "Interpret the current question using these "
            "constraints where applicable."
        )