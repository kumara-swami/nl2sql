import sqlglot
from sqlglot import exp


class SQLValidator:
    """
    Validates generated SQLite SQL for syntax, schema references,
    semantic conditions, and read-only execution.

    Supports multi-table SELECT queries and JOINs.
    """

    def __init__(self, sql: str, schema: dict = None):
        self.sql = sql.strip() if sql else ""
        self.schema = schema or {}

    # ========================================================
    # SQL PARSING
    # ========================================================

    def _parse_single_statement(self):
        """
        Parse exactly one SQL statement.

        sqlglot.parse() is used instead of parse_one() so additional
        statements cannot be silently ignored.
        """
        statements = sqlglot.parse(self.sql, read="sqlite")
        statements = [statement for statement in statements if statement is not None]

        if len(statements) != 1:
            raise ValueError("Exactly one SQL statement is allowed.")

        return statements[0]

    # ========================================================
    # SQL SYNTAX VALIDATION
    # ========================================================

    def validate(self):
        if not self.sql:
            return {
                "valid": False,
                "sql": self.sql,
                "error": "SQL query is empty."
            }

        try:
            parsed = self._parse_single_statement()

            return {
                "valid": True,
                "sql": self.sql,
                "error": None,
                "parsed": parsed.sql(dialect="sqlite")
            }

        except Exception as error:
            return {
                "valid": False,
                "sql": self.sql,
                "error": str(error)
            }

    # ========================================================
    # SCHEMA HELPERS
    # ========================================================

    @staticmethod
    def _normalize_identifier(identifier: str) -> str:
        return str(identifier).strip().casefold()

    def _get_database_tables(self):
        """
        Exclude schema metadata keys such as '_relationships'.
        """
        return {
            name: info
            for name, info in self.schema.items()
            if (
                isinstance(name, str)
                and not name.startswith("_")
                and isinstance(info, dict)
                and isinstance(info.get("columns", []), list)
            )
        }

    def _resolve_column(self, column_name: str, table_name: str):
        table_info = self._get_database_tables().get(table_name)

        if not table_info:
            return None

        actual_columns = [
            column.get("name")
            for column in table_info.get("columns", [])
            if isinstance(column, dict) and column.get("name") is not None
        ]

        # Exact match takes precedence. This preserves names with spaces.
        if column_name in actual_columns:
            return column_name

        normalized_target = self._normalize_identifier(column_name)

        matches = [
            actual_name
            for actual_name in actual_columns
            if self._normalize_identifier(actual_name) == normalized_target
        ]

        return matches[0] if len(matches) == 1 else None

    # ========================================================
    # TABLE AND ALIAS DISCOVERY
    # ========================================================

    def _get_table_aliases(self, parsed):
        """
        Return:
          aliases: SQL alias/name -> real database table
          referenced_tables: set of real database tables
          missing_tables: names not found in the uploaded database

        CTE names are treated as query-local names rather than physical
        database tables.
        """
        available_tables = self._get_database_tables()
        cte_names = {
            cte.alias_or_name
            for cte in parsed.find_all(exp.CTE)
            if cte.alias_or_name
        }

        aliases = {}
        referenced_tables = set()
        missing_tables = []

        for table in parsed.find_all(exp.Table):
            table_name = table.name
            alias = table.alias_or_name

            # A CTE reference is not a physical database table.
            if table_name in cte_names:
                continue

            if table_name in available_tables:
                referenced_tables.add(table_name)
                aliases[alias] = table_name
                aliases[table_name] = table_name
            elif table_name not in missing_tables:
                missing_tables.append(table_name)

        return aliases, referenced_tables, missing_tables

    # ========================================================
    # SCHEMA VALIDATION
    # ========================================================

    def validate_schema(self):
        if not self.sql:
            return {
                "valid": False,
                "error": "SQL query is empty.",
                "missing_tables": [],
                "missing_columns": [],
                "ambiguous_columns": []
            }

        available_tables = self._get_database_tables()

        if not available_tables:
            return {
                "valid": True,
                "error": None,
                "missing_tables": [],
                "missing_columns": [],
                "ambiguous_columns": []
            }

        try:
            parsed = self._parse_single_statement()
        except Exception as error:
            return {
                "valid": False,
                "error": str(error),
                "missing_tables": [],
                "missing_columns": [],
                "ambiguous_columns": []
            }

        table_aliases, referenced_tables, missing_tables = (
            self._get_table_aliases(parsed)
        )

        if missing_tables:
            return {
                "valid": False,
                "error": (
                    "SQL references table(s) that do not exist "
                    "in the current database: "
                    + ", ".join(missing_tables)
                ),
                "missing_tables": missing_tables,
                "missing_columns": [],
                "ambiguous_columns": []
            }

        # If the query has no physical table references (for example,
        # SELECT 1), there are no schema columns to validate.
        missing_columns = []
        ambiguous_columns = []

        for column in parsed.find_all(exp.Column):
            column_name = column.name
            qualifier = column.table

            if not column_name or column_name == "*":
                continue

            # Qualified column: table.column or alias.column
            if qualifier:
                actual_table = table_aliases.get(qualifier, qualifier)

                if actual_table not in available_tables:
                    missing_columns.append(
                        f"{qualifier}.{column_name}"
                    )
                    continue

                if self._resolve_column(column_name, actual_table) is None:
                    missing_columns.append(
                        f"{qualifier}.{column_name}"
                    )

            # Unqualified column: ensure it exists in exactly one
            # referenced table. Multiple matches are ambiguous in SQL.
            else:
                matching_tables = [
                    table_name
                    for table_name in referenced_tables
                    if self._resolve_column(column_name, table_name) is not None
                ]

                if not matching_tables:
                    missing_columns.append(column_name)
                elif len(matching_tables) > 1:
                    ambiguous_columns.append(column_name)

        missing_columns = list(dict.fromkeys(missing_columns))
        ambiguous_columns = list(dict.fromkeys(ambiguous_columns))

        if missing_columns or ambiguous_columns:
            errors = []

            if missing_columns:
                errors.append(
                    "Unknown column(s): " + ", ".join(missing_columns)
                )

            if ambiguous_columns:
                errors.append(
                    "Ambiguous unqualified column(s): "
                    + ", ".join(ambiguous_columns)
                    + ". Qualify them with a table name or alias."
                )

            return {
                "valid": False,
                "error": " ".join(errors),
                "missing_tables": [],
                "missing_columns": missing_columns,
                "ambiguous_columns": ambiguous_columns
            }

        return {
            "valid": True,
            "error": None,
            "missing_tables": [],
            "missing_columns": [],
            "ambiguous_columns": []
        }

    # ========================================================
    # SEMANTIC VALIDATION
    # ========================================================

    def validate_semantic_constraints(self, semantic_hints: list):
        if not semantic_hints:
            return {
                "valid": True,
                "error": None,
                "violations": []
            }

        try:
            parsed = self._parse_single_statement()
        except Exception as error:
            return {
                "valid": False,
                "error": (
                    "Cannot validate semantic constraints because "
                    f"the SQL could not be parsed: {error}"
                ),
                "violations": []
            }

        violations = []

        for hint in semantic_hints:
            if not isinstance(hint, dict):
                continue

            column_name = hint.get("column")
            operator = hint.get("operator", "=")
            expected_value = hint.get("value")
            hint_type = hint.get("type", "")

            if not column_name or expected_value is None:
                continue

            if hint_type in {
                "numeric_condition",
                "categorical_value"
            }:
                if not self._condition_exists(
                    parsed,
                    column_name,
                    operator,
                    expected_value,
                    hint.get("table") or hint.get("table_name")
                ):
                    violations.append(
                        f"Required condition is missing or does not "
                        f"match the requested value: "
                        f"{column_name} {operator} {expected_value}."
                    )

            elif hint_type == "boolean_condition":
                if not self._condition_exists(
                    parsed,
                    column_name,
                    "=",
                    expected_value,
                    hint.get("table") or hint.get("table_name")
                ):
                    violations.append(
                        f"Required Boolean condition is missing: "
                        f"{column_name} = {expected_value}."
                    )

        violations = list(dict.fromkeys(violations))

        if violations:
            return {
                "valid": False,
                "error": (
                    "Generated SQL does not satisfy all "
                    "semantic conditions extracted from the question."
                ),
                "violations": violations
            }

        return {
            "valid": True,
            "error": None,
            "violations": []
        }

    # ========================================================
    # SQL CONDITION INSPECTION
    # ========================================================

    def _condition_exists(
        self,
        parsed,
        expected_column,
        expected_operator,
        expected_value,
        expected_table=None
    ):
        comparison_types = {
            "=": exp.EQ,
            "!=": exp.NEQ,
            "<>": exp.NEQ,
            ">": exp.GT,
            "<": exp.LT,
            ">=": exp.GTE,
            "<=": exp.LTE
        }

        comparison_class = comparison_types.get(expected_operator)

        if comparison_class is None:
            return False

        for comparison in parsed.find_all(comparison_class):
            left = comparison.this
            right = comparison.expression

            if self._column_matches(
                left, expected_column, expected_table
            ) and self._value_matches(right, expected_value):
                return True

            if self._column_matches(
                right, expected_column, expected_table
            ) and self._value_matches(left, expected_value):
                return True

        return False

    def _column_matches(
        self,
        expression,
        expected_column,
        expected_table=None
    ):
        if not isinstance(expression, exp.Column):
            return False

        actual_name = expression.name

        names_match = (
            actual_name == expected_column
            or self._normalize_identifier(actual_name)
            == self._normalize_identifier(expected_column)
        )

        if not names_match:
            return False

        if expected_table:
            table_aliases, _, _ = self._get_table_aliases(
                self._parse_single_statement()
            )

            actual_qualifier = expression.table
            actual_table = table_aliases.get(
                actual_qualifier,
                actual_qualifier
            )

            expected_real_table = table_aliases.get(
                expected_table,
                expected_table
            )

            return actual_table == expected_real_table

        return True

    @staticmethod
    def _value_matches(expression, expected_value):
        if isinstance(expression, exp.Paren):
            expression = expression.this

        if isinstance(expression, exp.Literal):
            actual_value = expression.this

            if expression.is_string:
                return str(actual_value) == str(expected_value)

            try:
                return float(actual_value) == float(expected_value)
            except (ValueError, TypeError):
                return str(actual_value) == str(expected_value)

        return False

    # ========================================================
    # READ-ONLY VALIDATION
    # ========================================================

    def is_read_only(self):
        """
        Permit one SELECT statement (including SELECT with CTEs and
        UNION queries). Reject INSERT, UPDATE, DELETE, DDL, PRAGMA,
        multiple statements, and other command types.
        """
        try:
            parsed = self._parse_single_statement()

            return isinstance(
                parsed,
                (
                    exp.Select,
                    exp.Union
                )
            )

        except Exception:
            return False
