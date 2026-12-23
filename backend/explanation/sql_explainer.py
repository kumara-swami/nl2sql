import sqlglot
from sqlglot import exp

try:
    from ..language.localization import resolve_response_language
except ImportError:  # pragma: no cover - top-level backend sys.path import
    from language.localization import resolve_response_language


class SQLExplainer:
    """
    Produces dataset-agnostic natural-language explanations
    from generated SQLite SQL queries.

    Supported operations:
    - Record retrieval
    - Column projection
    - COUNT, SUM, AVG, MIN, MAX
    - GROUP BY and HAVING
    - WHERE conditions
    - JOIN operations
    - ORDER BY
    - LIMIT
    - DISTINCT
    """

    def __init__(self, sql: str, language: str = "en"):
        self.sql = (sql or "").strip()
        self.language = resolve_response_language(language)

    # ========================================================
    # PUBLIC EXPLANATION METHOD
    # ========================================================

    def explain(self, language: str | None = None):
        lang = resolve_response_language(language or self.language)

        if not self.sql:
            msg = (
                "SQL క్వెరీ అందించబడలేదు."
                if lang == "te"
                else ("SQL query అందించబడలేదు." if lang == "mixed" else "No SQL query was provided.")
            )
            return {
                "success": False,
                "explanation": msg,
                "language": lang,
            }

        try:
            parsed = sqlglot.parse_one(
                self.sql,
                dialect="sqlite",
            )

            if parsed is None:
                msg = (
                    "SQL క్వెరీని విశ్లేషించలేకపోయాము."
                    if lang == "te"
                    else ("SQL query parse కాలేదు." if lang == "mixed" else "The SQL query could not be parsed.")
                )
                return {
                    "success": False,
                    "explanation": msg,
                    "language": lang,
                }

            if lang in {"te", "mixed"} and isinstance(parsed, exp.Select):
                explanation = self._explain_select_multilingual(parsed, lang)
            else:
                explanation = self._explain_query(parsed)
                if lang == "te":
                    if isinstance(parsed, exp.Union):
                        explanation = "ఈ క్వెరీ అనేక SELECT క్వెరీల ఫలితాలను కలుపుతుంది."
                    elif isinstance(parsed, exp.With):
                        explanation = "తుది ఫలితాన్ని ఇచ్చే ముందు ఈ క్వెరీ ఒక CTE (Common Table Expression) ని నిర్వచిస్తుంది."

            return {
                "success": True,
                "explanation": explanation,
                "language": lang,
            }

        except Exception as error:
            return {
                "success": False,
                "explanation": (
                    f"Unable to explain the SQL query: {error}"
                ),
                "language": lang,
            }

    def _explain_select_multilingual(self, parsed: exp.Select, lang: str) -> str:
        """Produce deterministic Telugu or Mixed SQL explanation preserving exact identifiers & literals."""
        tables = self._get_tables(parsed)
        selected_columns = self._get_selected_columns(parsed)
        aggregates = self._get_aggregates(parsed)
        group_columns = self._get_group_columns(parsed)
        where_expression = parsed.args.get("where")
        having_expression = parsed.args.get("having")
        order_expression = parsed.args.get("order")
        limit_expression = parsed.args.get("limit")
        distinct = parsed.args.get("distinct")
        joins = list(parsed.find_all(exp.Join))

        parts: list[str] = []
        if aggregates:
            agg_txt = self._describe_aggregates(aggregates)
            if group_columns:
                grp_txt = ", ".join(group_columns)
                if lang == "te":
                    parts.append(f"ఈ క్వెరీ ప్రతి {grp_txt} ప్రకారం గణనలు ({agg_txt}) చేస్తుంది.")
                else:
                    parts.append(f"ఈ query ప్రతి {grp_txt} కోసం {agg_txt} లెక్కిస్తుంది.")
            else:
                if lang == "te":
                    parts.append(f"ఈ క్వెరీ గణన ({agg_txt}) చేస్తుంది.")
                else:
                    parts.append(f"ఈ query {agg_txt} calculate చేస్తుంది.")
        elif selected_columns:
            col_txt = ", ".join(selected_columns)
            if len(selected_columns) == 1 and selected_columns[0] == "all columns":
                parts.append(
                    "ఈ క్వెరీ సరిపోయే రికార్డులలోని అన్ని కాలమ్‌లను చూపిస్తుంది."
                    if lang == "te"
                    else "ఈ query matching records లోని అన్ని columns ని retrieve చేస్తుంది."
                )
            elif distinct:
                parts.append(
                    f"ఈ క్వెరీ {col_txt} యొక్క ప్రత్యేక (distinct) విలువలను చూపిస్తుంది."
                    if lang == "te"
                    else f"ఈ query {col_txt} కోసం distinct values ని చూపిస్తుంది."
                )
            else:
                parts.append(
                    f"ఈ క్వెరీ {col_txt} కాలమ్‌లను చూపిస్తుంది."
                    if lang == "te"
                    else f"ఈ query {col_txt} columns ని చూపిస్తుంది."
                )

        if tables:
            tbl_txt = ", ".join(tables)
            if lang == "te":
                parts.append(f"డేటా {tbl_txt} టేబుల్(ల) నుండి తీసుకోబడింది.")
            else:
                parts.append(f"Data {tbl_txt} table(s) నుండి వస్తోంది.")

        if joins:
            parts.append(
                f"{len(joins)} JOIN సంబంధం(లు) ఉపయోగించబడ్డాయి."
                if lang == "te"
                else f"{len(joins)} JOIN operation(s) use చేయబడ్డాయి."
            )

        if where_expression:
            cond = where_expression.this.sql(dialect="sqlite")
            parts.append(
                f"వడపోత నియమం (WHERE): {cond}."
                if lang == "te"
                else f"Filter condition (WHERE): {cond}."
            )

        if having_expression:
            hcond = having_expression.this.sql(dialect="sqlite")
            parts.append(
                f"సమూహ నియమం (HAVING): {hcond}."
                if lang == "te"
                else f"Group filter (HAVING): {hcond}."
            )

        if order_expression:
            ord_txt = ", ".join(o.sql(dialect="sqlite") for o in order_expression.expressions)
            parts.append(
                f"క్రమం (ORDER BY): {ord_txt}."
                if lang == "te"
                else f"Sorting (ORDER BY): {ord_txt}."
            )

        if limit_expression:
            lim_txt = limit_expression.expression.sql(dialect="sqlite")
            parts.append(
                f"గరిష్టంగా {lim_txt} పంక్తులకు పరిమితం చేయబడింది."
                if lang == "te"
                else f"Results {lim_txt} rows కి limit చేయబడ్డాయి."
            )

        return " ".join(parts)

    # ========================================================
    # QUERY TYPE DISPATCH
    # ========================================================

    def _explain_query(self, parsed):

        if isinstance(parsed, exp.Select):
            return self._explain_select(parsed)

        if isinstance(parsed, exp.Union):
            return (
                "This query combines the results of multiple "
                "SELECT queries."
            )

        if isinstance(parsed, exp.With):
            return (
                "This query defines a common table expression "
                "before producing the final result."
            )

        return (
            "This SQL query performs a database operation."
        )

    # ========================================================
    # SELECT EXPLANATION
    # ========================================================

    def _explain_select(self, parsed):

        parts = []

        tables = self._get_tables(parsed)
        selected_columns = self._get_selected_columns(parsed)
        aggregates = self._get_aggregates(parsed)
        group_columns = self._get_group_columns(parsed)

        where_expression = parsed.args.get("where")
        having_expression = parsed.args.get("having")
        order_expression = parsed.args.get("order")
        limit_expression = parsed.args.get("limit")
        distinct = parsed.args.get("distinct")

        joins = list(parsed.find_all(exp.Join))

        # ----------------------------------------------------
        # 1. Explain the main operation
        # ----------------------------------------------------

        if aggregates:

            aggregate_text = self._describe_aggregates(
                aggregates
            )

            if group_columns:

                group_text = self._format_columns(
                    group_columns
                )

                parts.append(
                    f"This query {aggregate_text} "
                    f"for each {group_text}."
                )

            else:

                parts.append(
                    f"This query {aggregate_text}."
                )

        elif selected_columns:

            if (
                len(selected_columns) == 1
                and selected_columns[0] == "all columns"
            ):

                parts.append(
                    "This query retrieves all columns "
                    "from the matching records."
                )

            elif distinct:

                parts.append(
                    "This query retrieves distinct values "
                    f"for {self._format_columns(selected_columns)}."
                )

            else:

                parts.append(
                    "This query retrieves "
                    f"{self._format_columns(selected_columns)} "
                    "from the matching records."
                )

        else:

            parts.append(
                "This query retrieves matching records."
            )

        # ----------------------------------------------------
        # 2. Explain source tables
        # ----------------------------------------------------

        if tables:

            if len(tables) == 1:

                parts.append(
                    f"The data comes from the "
                    f"{tables[0]} table."
                )

            else:

                parts.append(
                    "The query uses the following tables: "
                    f"{', '.join(tables)}."
                )

        # ----------------------------------------------------
        # 3. Explain joins
        # ----------------------------------------------------

        if joins:

            parts.append(
                self._describe_joins(joins)
            )

        # ----------------------------------------------------
        # 4. Explain WHERE conditions
        # ----------------------------------------------------

        if where_expression:

            condition_text = self._condition_to_text(
                where_expression.this
            )

            if condition_text:

                parts.append(
                    "The query filters records where "
                    f"{condition_text}."
                )

        # ----------------------------------------------------
        # 5. Explain GROUP BY
        # ----------------------------------------------------

        if group_columns and not aggregates:

            parts.append(
                "The results are grouped by "
                f"{self._format_columns(group_columns)}."
            )

        # ----------------------------------------------------
        # 6. Explain HAVING
        # ----------------------------------------------------

        if having_expression:

            having_text = self._condition_to_text(
                having_expression.this
            )

            if having_text:

                parts.append(
                    "After grouping, the query keeps "
                    f"groups where {having_text}."
                )

        # ----------------------------------------------------
        # 7. Explain ORDER BY
        # ----------------------------------------------------

        if order_expression:

            order_text = self._describe_order(
                order_expression
            )

            if order_text:
                parts.append(order_text)

        # ----------------------------------------------------
        # 8. Explain LIMIT
        # ----------------------------------------------------

        if limit_expression:

            limit_value = limit_expression.expression

            parts.append(
                f"The result is limited to "
                f"{limit_value} rows."
            )

        return " ".join(parts)

    # ========================================================
    # TABLE EXTRACTION
    # ========================================================

    def _get_tables(self, parsed):

        tables = []

        for table in parsed.find_all(exp.Table):

            table_name = table.name

            if table_name and table_name not in tables:
                tables.append(table_name)

        return tables

    # ========================================================
    # SELECTED COLUMN EXTRACTION
    # ========================================================

    def _get_selected_columns(self, parsed):

        columns = []

        for expression in parsed.expressions:

            if isinstance(expression, exp.Star):

                columns.append("all columns")

            elif isinstance(expression, exp.Column):

                columns.append(
                    self._readable_column(expression.name)
                )

            elif isinstance(expression, exp.Alias):

                alias = expression.alias
                original = expression.this

                if isinstance(original, exp.Column):

                    column_name = self._readable_column(
                        original.name
                    )

                    if alias:

                        columns.append(
                            f"{column_name} as "
                            f"{self._readable_column(alias)}"
                        )

                    else:

                        columns.append(column_name)

                elif isinstance(original, exp.Star):

                    columns.append("all columns")

                else:

                    columns.append(
                        self._expression_description(original)
                    )

            else:

                # Do not omit expressions such as computed
                # columns or scalar expressions from explanations.
                columns.append(
                    self._expression_description(expression)
                )

        return columns

    # ========================================================
    # AGGREGATE EXTRACTION
    # ========================================================

    def _get_aggregates(self, parsed):

        aggregates = []

        aggregate_classes = (
            exp.Count,
            exp.Avg,
            exp.Sum,
            exp.Max,
            exp.Min,
        )

        for expression in parsed.find_all(
            aggregate_classes
        ):

            if isinstance(expression, exp.Count):
                function_name = "count"

            elif isinstance(expression, exp.Avg):
                function_name = "average"

            elif isinstance(expression, exp.Sum):
                function_name = "sum"

            elif isinstance(expression, exp.Max):
                function_name = "maximum"

            elif isinstance(expression, exp.Min):
                function_name = "minimum"

            else:
                continue

            aggregates.append(
                {
                    "function": function_name,
                    "expression": expression,
                }
            )

        return aggregates

    # ========================================================
    # AGGREGATE DESCRIPTIONS
    # ========================================================

    def _describe_aggregates(self, aggregates):

        descriptions = []

        for aggregate in aggregates:

            function_name = aggregate["function"]
            expression = aggregate["expression"]

            column = self._aggregate_column(expression)

            readable_column = (
                self._readable_column(column)
                if column
                else None
            )

            if function_name == "count":

                if self._counts_all_records(expression):

                    descriptions.append(
                        "counts the matching records"
                    )

                elif readable_column:

                    descriptions.append(
                        f"counts the non-null values of "
                        f"{readable_column}"
                    )

                else:

                    descriptions.append(
                        "counts the matching values"
                    )

            elif function_name == "average":

                if readable_column:

                    descriptions.append(
                        f"calculates the average of "
                        f"{readable_column}"
                    )

                else:

                    descriptions.append(
                        "calculates an average value"
                    )

            elif function_name == "sum":

                if readable_column:

                    descriptions.append(
                        f"calculates the total of "
                        f"{readable_column}"
                    )

                else:

                    descriptions.append(
                        "calculates a total value"
                    )

            elif function_name == "maximum":

                if readable_column:

                    descriptions.append(
                        f"finds the maximum value of "
                        f"{readable_column}"
                    )

                else:

                    descriptions.append(
                        "finds the maximum value"
                    )

            elif function_name == "minimum":

                if readable_column:

                    descriptions.append(
                        f"finds the minimum value of "
                        f"{readable_column}"
                    )

                else:

                    descriptions.append(
                        "finds the minimum value"
                    )

        if not descriptions:
            return "retrieves the requested aggregate results"

        if len(descriptions) == 1:
            return descriptions[0]

        if len(descriptions) == 2:

            return (
                f"{descriptions[0]} and "
                f"{descriptions[1]}"
            )

        return (
            ", ".join(descriptions[:-1])
            + ", and "
            + descriptions[-1]
        )

    # ========================================================
    # COUNT(*) DETECTION
    # ========================================================

    def _counts_all_records(self, expression):

        if not isinstance(expression, exp.Count):
            return False

        for node in expression.walk():

            if isinstance(node, exp.Star):
                return True

        return False

    # ========================================================
    # AGGREGATE COLUMN EXTRACTION
    # ========================================================

    def _aggregate_column(self, expression):

        for column in expression.find_all(exp.Column):
            return column.name

        return None

    # ========================================================
    # GROUP BY EXTRACTION
    # ========================================================

    def _get_group_columns(self, parsed):

        group_expression = parsed.args.get("group")

        if not group_expression:
            return []

        columns = []

        for expression in group_expression.expressions:

            if isinstance(expression, exp.Column):

                columns.append(
                    self._readable_column(expression.name)
                )

            else:

                columns.append(
                    self._expression_description(expression)
                )

        return columns

    # ========================================================
    # CONDITION DESCRIPTION
    # ========================================================

    def _condition_to_text(self, condition):

        if isinstance(condition, exp.Paren):

            return self._condition_to_text(
                condition.this
            )

        if isinstance(condition, exp.And):

            left = self._condition_to_text(
                condition.this
            )

            right = self._condition_to_text(
                condition.expression
            )

            return f"{left} and {right}"

        if isinstance(condition, exp.Or):

            left = self._condition_to_text(
                condition.this
            )

            right = self._condition_to_text(
                condition.expression
            )

            return f"{left} or {right}"

        comparison_operators = (
            (exp.EQ, "is"),
            (exp.NEQ, "is not"),
            (exp.GT, "is greater than"),
            (exp.GTE, "is greater than or equal to"),
            (exp.LT, "is less than"),
            (exp.LTE, "is less than or equal to"),
            (exp.Like, "matches"),
        )

        for expression_type, operator_text in comparison_operators:

            if isinstance(condition, expression_type):

                return self._comparison_text(
                    condition,
                    operator_text,
                )

        if isinstance(condition, exp.In):

            column = self._expression_description(
                condition.this
            )

            values = [
                self._expression_description(value)
                for value in condition.expressions
            ]

            if condition.args.get("query") is not None:

                return (
                    f"{column} matches the values "
                    "returned by a subquery"
                )

            return (
                f"{column} is one of "
                f"{', '.join(values)}"
            )

        if isinstance(condition, exp.Between):

            column = self._expression_description(
                condition.this
            )

            low = self._expression_description(
                condition.args.get("low")
            )

            high = self._expression_description(
                condition.args.get("high")
            )

            return (
                f"{column} is between {low} and {high}"
            )

        if isinstance(condition, exp.Is):

            left = self._expression_description(
                condition.this
            )

            right = self._expression_description(
                condition.expression
            )

            return f"{left} is {right}"

        if isinstance(condition, exp.Not):

            inner = self._condition_to_text(
                condition.this
            )

            return f"not ({inner})"

        if isinstance(condition, exp.Exists):

            return "a matching record exists in a subquery"

        return self._condition_sql_text(condition)

    # ========================================================
    # COMPARISON DESCRIPTION
    # ========================================================

    def _comparison_text(
        self,
        condition,
        operator_text,
    ):

        left = self._expression_description(
            condition.this
        )

        right = self._expression_description(
            condition.expression
        )

        return f"{left} {operator_text} {right}"

    # ========================================================
    # EXPRESSION DESCRIPTION
    # ========================================================

    def _expression_description(self, expression):

        if expression is None:
            return ""

        if isinstance(expression, exp.Column):

            return self._readable_column(
                expression.name
            )

        if isinstance(expression, exp.Star):
            return "all records"

        if isinstance(expression, exp.Literal):

            if expression.is_string:

                value = str(expression.this).replace(
                    "'",
                    "''",
                )

                return f"'{value}'"

            return str(expression.this)

        if isinstance(expression, exp.Null):
            return "NULL"

        if isinstance(expression, exp.Boolean):

            return str(
                expression.this
            ).lower()

        if isinstance(expression, exp.Count):
            return "the count"

        if isinstance(expression, exp.Avg):
            return "the average"

        if isinstance(expression, exp.Sum):
            return "the total"

        if isinstance(expression, exp.Max):
            return "the maximum value"

        if isinstance(expression, exp.Min):
            return "the minimum value"

        return expression.sql(dialect="sqlite")

    # ========================================================
    # CONDITION SQL FALLBACK
    # ========================================================

    def _condition_sql_text(self, condition):

        return condition.sql(
            dialect="sqlite"
        )

    # ========================================================
    # JOIN DESCRIPTION
    # ========================================================

    def _describe_joins(self, joins):

        if len(joins) == 1:

            join = joins[0]
            table = join.this

            table_name = (
                table.name
                if isinstance(table, exp.Table)
                else str(table)
            )

            return (
                f"The query joins the {table_name} table "
                "with another data source."
            )

        return (
            f"The query contains {len(joins)} join operations."
        )

    # ========================================================
    # ORDER BY DESCRIPTION
    # ========================================================

    def _describe_order(self, order_expression):

        order_items = []

        for ordered in order_expression.expressions:

            column_text = self._expression_description(
                ordered.this
            )

            if ordered.args.get("desc"):

                order_items.append(
                    f"{column_text} in descending order"
                )

            else:

                order_items.append(
                    f"{column_text} in ascending order"
                )

        if not order_items:
            return ""

        return (
            "The results are sorted by "
            + ", ".join(order_items)
            + "."
        )

    # ========================================================
    # COLUMN LIST FORMATTING
    # ========================================================

    def _format_columns(self, columns):

        if not columns:
            return ""

        if len(columns) == 1:
            return columns[0]

        if len(columns) == 2:

            return (
                f"{columns[0]} and {columns[1]}"
            )

        return (
            ", ".join(columns[:-1])
            + ", and "
            + columns[-1]
        )

    # ========================================================
    # READABLE COLUMN NAMES
    # ========================================================

    def _readable_column(self, column):

        if not column:
            return ""

        column = str(column).strip()

        return column.replace("_", " ")