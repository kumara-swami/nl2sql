import re

from .multilingual_normalizer import MultilingualNormalizer


class QueryProcessor:

    def __init__(
        self,
        query: str,
        schema: dict = None,
        previous_language: str | None = None,
        custom_value_aliases: dict[str, list[str]] | None = None,
    ):
        self.original_query = query
        self.schema = schema or {}
        self.previous_language = previous_language
        self.custom_value_aliases = custom_value_aliases
        self.normalizer = MultilingualNormalizer()

    # ==============================================================
    # MAIN PROCESSING
    # ==============================================================

    def process(self):
        if not self.original_query:
            raise ValueError("Query cannot be empty.")

        query = self.original_query.strip()

        if not query:
            raise ValueError("Query cannot be empty.")

        # Normalize whitespace without removing spaces inside phrases.
        query = re.sub(r"\s+", " ", query).strip()

        multilingual = self.normalizer.normalize(
            query,
            schema=self.schema,
            previous_language=self.previous_language,
            custom_value_aliases=self.custom_value_aliases,
        )
        normalized_query = multilingual.normalized_question or query

        # Extract semantic hints from the normalized query while preserving original query
        semantic_hints = self._extract_semantic_hints(normalized_query)

        # Ensure resolved exact/alias literal candidates are represented if not duplicated
        seen_vals = {
            (str(h.get("table")), str(h.get("column")), str(h.get("value")))
            for h in semantic_hints
            if isinstance(h, dict) and h.get("type") == "filter_value"
        }
        for vc in multilingual.resolved_value_candidates:
            key = (str(vc.get("table")), str(vc.get("column")), str(vc.get("matched_value")))
            if key not in seen_vals and vc.get("table") and vc.get("column"):
                seen_vals.add(key)
                semantic_hints.append({
                    "type": "filter_value",
                    "table": vc["table"],
                    "column": vc["column"],
                    "value": vc["matched_value"],
                    "matched_text": vc.get("user_text", vc["matched_value"]),
                    "match_kind": vc.get("match_kind", "exact"),
                })

        return {
            "original_query": self.original_query,
            "processed_query": normalized_query,
            "semantic_hints": semantic_hints,
            "detected_language": multilingual.detected_language,
            "language_detection": multilingual.language_detection,
            "multilingual_normalization": multilingual.to_dict(),
            "intent_cues": multilingual.intent_cues,
            "preserved_literals": multilingual.preserved_literals,
            "needs_clarification": multilingual.needs_clarification,
            "clarification_reasons": multilingual.clarification_reasons,
        }

    # ==============================================================
    # SEMANTIC HINT EXTRACTION
    # ==============================================================

    def _extract_semantic_hints(self, query: str):
        hints = []

        if not self.schema:
            return hints

        query_lower = query.lower()

        for table_name, table_info in self.schema.items():

            # Internal schema metadata (for example, "_relationships")
            # is not a table definition and must not be processed as one.
            if str(table_name).startswith("_"):
                continue

            if not isinstance(table_info, dict):
                continue

            table_columns = table_info.get("columns", [])

            if not isinstance(table_columns, (list, tuple)):
                continue

            for column in table_columns:
                if not isinstance(column, dict):
                    continue

                column_name = column.get("name", "")

                if not isinstance(column_name, str):
                    continue

                if not column_name.strip():
                    continue

                sample_values = column.get("sample_values", [])

                # --------------------------------------------------
                # 1. Match actual categorical values in the dataset
                # --------------------------------------------------

                value_hints = self._match_sample_values(
                    query_lower=query_lower,
                    table_name=table_name,
                    column_name=column_name,
                    sample_values=sample_values
                )

                hints.extend(value_hints)

                # --------------------------------------------------
                # 2. Extract numeric comparison conditions
                # --------------------------------------------------

                numeric_hint = self._extract_numeric_condition(
                    query=query,
                    table_name=table_name,
                    column=column
                )

                if numeric_hint:
                    hints.append(numeric_hint)

                # --------------------------------------------------
                # 3. Handle generic yes/no columns
                # --------------------------------------------------

                normalized_values = {
                    str(value).strip().lower()
                    for value in sample_values
                    if value is not None
                }

                if {"yes", "no"}.issubset(normalized_values):

                    boolean_hint = self._detect_boolean_condition(
                        query_lower=query_lower,
                        table_name=table_name,
                        column_name=column_name
                    )

                    if boolean_hint:
                        hints.append(boolean_hint)

        return self._remove_duplicate_hints(hints)

    # ==============================================================
    # NUMERIC CONDITION EXTRACTION
    # ==============================================================

    def _extract_numeric_condition(
        self,
        query: str,
        table_name: str,
        column: dict
    ):
        """
        Extract numerical comparisons dynamically using schema metadata.

        Supported English examples:
            age greater than 20
            age is greater than 20
            salary less than 50000
            price at least 100
            rating at most 5
            age equal to 25
            age greater than or equal to 18
            age less than or equal to 60

        Supported Telugu comparison phrases:
            కంటే ఎక్కువ       -> greater than
            కంటే తక్కువ       -> less than
            కనీసం             -> at least
            గరిష్టంగా          -> maximum

        Column names are obtained from the uploaded schema.
        """

        column_name = column.get("name", "")

        if not isinstance(column_name, str) or not column_name.strip():
            return None

        if not self._is_numeric_column(column):
            return None

        column_pattern = self._build_column_pattern(column_name)

        if not column_pattern:
            return None

        # Supports integers, decimals, negative numbers and thousands
        # separators, such as 20, 19.5, -5 and 50,000.
        number_pattern = r"(-?\d[\d,]*(?:\.\d+)?)"

        # Check multi-word operators before shorter operators.
        # Every item must contain exactly two values:
        # (regular_expression, SQL_operator)
        operator_patterns = [
            (
                r"(?:greater\s+than\s+or\s+equal\s+to|"
                r"greater\s+than\s+or\s+equal|"
                r"greater\s+than\s+or\s+equals?|"
                r"at\s+least|"
                r"no\s+less\s+than|"
                r"not\s+less\s+than|"
                r"minimum\s+of|"
                r"కంటే\s+ఎక్కువ\s+లేదా\s+సమానం|"
                r"కనీసం)",
                ">="
            ),
            (
                r"(?:less\s+than\s+or\s+equal\s+to|"
                r"less\s+than\s+or\s+equal|"
                r"less\s+than\s+or\s+equals?|"
                r"at\s+most|"
                r"no\s+more\s+than|"
                r"not\s+greater\s+than|"
                r"maximum\s+of|"
                r"కంటే\s+తక్కువ\s+లేదా\s+సమానం|"
                r"గరిష్టంగా)",
                "<="
            ),
            (
                r"(?:greater\s+than|more\s+than|above|over|exceeds?|"
                r"కంటే\s+ఎక్కువ|"
                r"కంటే\s+పెద్ద|"
                r"మించి)",
                ">"
            ),
            (
                r"(?:less\s+than|fewer\s+than|below|under|"
                r"కంటే\s+తక్కువ|"
                r"కంటే\s+చిన్న)",
                "<"
            ),
            (
                r"(?:not\s+equal\s+to|does\s+not\s+equal|"
                r"different\s+from|is\s+not|"
                r"సమానం\s+కాదు)",
                "!="
            ),
            (
                r"(?:equal\s+to|equals?|exactly|సమానం)",
                "="
            ),
        ]

        query_lower = query.lower()

        for operator_words, operator in operator_patterns:

            # ------------------------------------------------------
            # Pattern 1:
            # "age is greater than 20" / "salary greater than 50000"
            # ------------------------------------------------------

            pattern_after_column = (
                rf"(?<![a-z0-9_])"
                rf"{column_pattern}"
                rf"(?![a-z0-9_])"
                rf"\s+(?:is\s+)?"
                rf"{operator_words}"
                rf"\s+"
                rf"{number_pattern}"
                rf"(?![\d.])"
            )

            match = re.search(
                pattern_after_column,
                query_lower,
                flags=re.IGNORECASE
            )

            if match:
                number = self._parse_matched_number(match.group(1))

                if number is not None:
                    return self._build_numeric_hint(
                        table_name=table_name,
                        column_name=column_name,
                        operator=operator,
                        value=number,
                        matched_text=match.group(0)
                    )

            # ------------------------------------------------------
            # Pattern 2:
            # "greater than 20 for age" / "less than 40 marks"
            # ------------------------------------------------------

            pattern_before_column = (
                rf"{operator_words}"
                rf"\s+"
                rf"{number_pattern}"
                rf"(?![\d.])"
                rf"\s+(?:(?:for|in|of)\s+)?"
                rf"{column_pattern}"
                rf"(?![a-z0-9_])"
            )

            match = re.search(
                pattern_before_column,
                query_lower,
                flags=re.IGNORECASE
            )

            if match:
                number = self._parse_matched_number(match.group(1))

                if number is not None:
                    return self._build_numeric_hint(
                        table_name=table_name,
                        column_name=column_name,
                        operator=operator,
                        value=number,
                        matched_text=match.group(0)
                    )

            # ------------------------------------------------------
            # Pattern 2b (column-grounded SOV / Telugu order):
            # "salary 50000 కంటే ఎక్కువ" or "16 కంటే ఎక్కువ age"
            # ------------------------------------------------------

            pattern_column_number_op = (
                rf"(?<![a-z0-9_])"
                rf"{column_pattern}"
                rf"(?![a-z0-9_])"
                rf"\s+{number_pattern}"
                rf"(?![\d.])"
                rf"\s*(?:సంవత్సరాల|సంవత్సరం|ఏళ్లు|ఏళ్ల|వయస్సు)?"
                rf"\s+{operator_words}"
            )

            match = re.search(
                pattern_column_number_op,
                query_lower,
                flags=re.IGNORECASE
            )

            if match:
                number = self._parse_matched_number(match.group(1))

                if number is not None:
                    return self._build_numeric_hint(
                        table_name=table_name,
                        column_name=column_name,
                        operator=operator,
                        value=number,
                        matched_text=match.group(0)
                    )

            pattern_number_op_column = (
                rf"{number_pattern}"
                rf"(?![\d.])"
                rf"\s*(?:సంవత్సరాల|సంవత్సరం|ఏళ్లు|ఏళ్ల|వయస్సు)?"
                rf"\s+{operator_words}"
                rf"\s+{column_pattern}"
                rf"(?![a-z0-9_])"
            )

            match = re.search(
                pattern_number_op_column,
                query_lower,
                flags=re.IGNORECASE
            )

            if match:
                number = self._parse_matched_number(match.group(1))

                if number is not None:
                    return self._build_numeric_hint(
                        table_name=table_name,
                        column_name=column_name,
                        operator=operator,
                        value=number,
                        matched_text=match.group(0)
                    )

        # ----------------------------------------------------------
        # Pattern 3 (semantic age cues only):
        # Only assign an unlabelled comparison to a column when an
        # explicit age cue ("older than 20", "16 సంవత్సరాల కంటే ఎక్కువ")
        # matches a uniquely identifiable age column in the schema.
        # Unrelated numeric columns are never matched to bare numbers.
        # ----------------------------------------------------------

        if self._is_unique_age_column(table_name, column_name):
            for operator_words, operator in operator_patterns:
                telugu_age_pattern = (
                    rf"{number_pattern}"
                    rf"\s*(?:సంవత్సరాల|సంవత్సరం|ఏళ్లు|ఏళ్ల|వయస్సు)"
                    rf"\s+{operator_words}"
                )

                match = re.search(
                    telugu_age_pattern,
                    query_lower,
                    flags=re.IGNORECASE
                )

                if match:
                    number = self._parse_matched_number(match.group(1))

                    if number is not None:
                        return self._build_numeric_hint(
                            table_name=table_name,
                            column_name=column_name,
                            operator=operator,
                            value=number,
                            matched_text=match.group(0)
                        )

            english_age_patterns = [
                (rf"\bolder\s+than\s+{number_pattern}(?![\d.])", ">"),
                (rf"\byounger\s+than\s+{number_pattern}(?![\d.])", "<"),
            ]

            for age_pattern, operator in english_age_patterns:
                match = re.search(
                    age_pattern,
                    query_lower,
                    flags=re.IGNORECASE
                )

                if match:
                    number = self._parse_matched_number(match.group(1))

                    if number is not None:
                        return self._build_numeric_hint(
                            table_name=table_name,
                            column_name=column_name,
                            operator=operator,
                            value=number,
                            matched_text=match.group(0)
                        )

        # ----------------------------------------------------------
        # Pattern 4:
        # Handle explicit symbolic comparisons:
        #
        # age > 20
        # salary <= 50000
        # rating = 5
        # ----------------------------------------------------------

        symbolic_operators = [
            (">=", ">="),
            ("<=", "<="),
            ("!=", "!="),
            ("<>", "!="),
            (">", ">"),
            ("<", "<"),
            ("=", "="),
        ]

        for symbol, operator in symbolic_operators:

            pattern = (
                rf"(?<![a-z0-9_])"
                rf"{column_pattern}"
                rf"(?![a-z0-9_])"
                rf"\s*"
                rf"{re.escape(symbol)}"
                rf"\s*"
                rf"{number_pattern}"
                rf"(?![\d.])"
            )

            match = re.search(
                pattern,
                query_lower,
                flags=re.IGNORECASE
            )

            if match:
                number = self._parse_matched_number(match.group(1))

                if number is not None:
                    return self._build_numeric_hint(
                        table_name=table_name,
                        column_name=column_name,
                        operator=operator,
                        value=number,
                        matched_text=match.group(0)
                    )

        return None

    # ==============================================================
    # NUMERIC HELPER METHODS
    # ==============================================================

    def _is_numeric_column(self, column: dict) -> bool:
        data_type = str(
            column.get("data_type")
            or column.get("type")
            or ""
        ).lower()

        numeric_types = (
            "int",
            "integer",
            "float",
            "double",
            "decimal",
            "numeric",
            "real",
            "number",
        )

        if any(numeric_type in data_type for numeric_type in numeric_types):
            return True

        non_numeric_types = (
            "text",
            "char",
            "clob",
            "str",
            "bool",
            "date",
            "time",
        )
        if any(marker in data_type for marker in non_numeric_types):
            return False

        sample_values = [
            value
            for value in column.get("sample_values", [])
            if value is not None and str(value).strip() != ""
        ]
        return bool(sample_values) and all(
            self._to_number(value) is not None
            for value in sample_values
        )

    def _is_unique_age_column(self, table_name: str, column_name: str) -> bool:
        """Return True only if (table_name, column_name) is the sole age column."""
        age_matches = []
        for tbl_name, tbl_info in self.schema.items():
            if str(tbl_name).startswith("_") or not isinstance(tbl_info, dict):
                continue
            for col in tbl_info.get("columns", []):
                if not isinstance(col, dict):
                    continue
                col_name = col.get("name", "")
                if not isinstance(col_name, str) or not self._is_numeric_column(col):
                    continue
                normalized = re.sub(r"[^a-z0-9]+", " ", col_name.casefold()).strip()
                if re.search(r"\b(?:age|aged|years?\s*old)\b", normalized):
                    age_matches.append((tbl_name, col_name))

        return len(age_matches) == 1 and age_matches[0] == (table_name, column_name)

    @staticmethod
    def _parse_matched_number(value):
        try:
            number = float(value.replace(",", ""))

            if number.is_integer():
                return int(number)

            return number

        except (ValueError, TypeError, AttributeError):
            return None

    @staticmethod
    def _to_number(value):
        if value is None or isinstance(value, bool):
            return None

        try:
            return float(str(value).replace(",", "").strip())

        except (ValueError, TypeError):
            return None

    @staticmethod
    def _build_numeric_hint(
        table_name,
        column_name,
        operator,
        value,
        matched_text
    ):
        return {
            "type": "numeric_condition",
            "table": table_name,
            "column": column_name,
            "operator": operator,
            "value": value,
            "matched_text": matched_text,
            "reason": (
                "A numerical comparison was extracted "
                "using the uploaded dataset schema."
            )
        }

    @staticmethod
    def _build_column_pattern(column_name: str):
        """
        Match column names case-insensitively.

        Spaces and underscores are treated as equivalent separators.

        Examples:
            Total Revenue
            total_revenue
            TOTAL REVENUE
        """

        parts = re.split(r"[\s_]+", column_name.strip())

        parts = [
            re.escape(part)
            for part in parts
            if part
        ]

        if not parts:
            return None

        return r"[\s_]+".join(parts)

    # ==============================================================
    # CATEGORICAL VALUE MATCHING
    # ==============================================================

    def _match_sample_values(
        self,
        query_lower: str,
        table_name: str,
        column_name: str,
        sample_values: list
    ):
        hints = []

        if not sample_values:
            return hints

        # Normalize whitespace in the user's query.
        normalized_query = re.sub(r"\s+", " ", query_lower).strip()

        # Optional multilingual aliases.
        # Keys are actual dataset values; values are possible ways
        # users may refer to those values in Telugu or English.
        #
        # This is an extensible alias dictionary, not a requirement
        # that every dataset contain these values.
        value_aliases = {
            "VISAKHAPATNAM": [
                "విశాఖపట్నం",
                "విశాఖ",
                "visakhapatnam",
                "vizag"
            ],
            "SRIKAKULAM": [
                "శ్రీకాకుళం",
                "srikakulam"
            ],
            "GUNTUR": [
                "గుంటూరు",
                "guntur"
            ]
        }

        for sample_value in sample_values:

            if sample_value is None:
                continue

            actual_value = str(sample_value).strip()

            if not actual_value:
                continue

            value_lower = actual_value.lower()

            # Ignore extremely short values to avoid accidental matches.
            if len(value_lower) < 2:
                continue

            # Start with the actual value present in the dataset.
            candidate_phrases = [value_lower]

            # Add known aliases for the actual value, if available.
            aliases = value_aliases.get(actual_value.upper(), [])
            candidate_phrases.extend(
                alias.lower().strip()
                for alias in aliases
                if isinstance(alias, str) and alias.strip()
            )

            matched_phrase = None

            for phrase in candidate_phrases:

                if not phrase:
                    continue

                # Use word boundaries for Latin text.
                # Telugu text uses Unicode characters, so use direct
                # phrase matching with whitespace/punctuation boundaries.
                if re.fullmatch(r"[a-z0-9_\s-]+", phrase):

                    pattern = (
                        r"(?<![a-z0-9_])"
                        + re.escape(phrase)
                        + r"(?![a-z0-9_])"
                    )

                    found = re.search(pattern, normalized_query)

                else:

                    pattern = (
                        r"(?<!\w)"
                        + re.escape(phrase)
                        + r"(?!\w)"
                    )

                    found = re.search(
                        pattern,
                        normalized_query,
                        flags=re.UNICODE
                    )

                if found:
                    matched_phrase = phrase
                    break

            if matched_phrase:

                hints.append({
                    "type": "categorical_value",
                    "table": table_name,
                    "column": column_name,
                    "operator": "=",
                    "value": actual_value,
                    "matched_text": matched_phrase,
                    "reason": (
                        "User query matches an actual dataset value "
                        "or a configured multilingual alias."
                    )
                })

        return hints

    # ==============================================================
    # BOOLEAN CONDITION HANDLING
    # ==============================================================

    def _detect_boolean_condition(
        self,
        query_lower: str,
        table_name: str,
        column_name: str
    ):

        column_pattern = self._build_column_pattern(column_name)

        if not column_pattern:
            return None

        negative_patterns = [
            rf"\bnot\s+{column_pattern}\b",
            rf"\bno\s+{column_pattern}\b",
            rf"\bwithout\s+{column_pattern}\b",
            rf"\bdid\s+not\s+{column_pattern}\b",
            rf"\bdidn't\s+{column_pattern}\b",
        ]

        for pattern in negative_patterns:

            if re.search(pattern, query_lower):

                return {
                    "type": "boolean_condition",
                    "table": table_name,
                    "column": column_name,
                    "operator": "=",
                    "value": "no",
                    "reason": (
                        "Negative language indicates "
                        "the no value."
                    )
                }

        positive_patterns = [
            rf"\b{column_pattern}\b",
            rf"\bhas\s+{column_pattern}\b",
            rf"\bhave\s+{column_pattern}\b",
            rf"\bwith\s+{column_pattern}\b",
        ]

        for pattern in positive_patterns:

            if re.search(pattern, query_lower):

                return {
                    "type": "boolean_condition",
                    "table": table_name,
                    "column": column_name,
                    "operator": "=",
                    "value": "yes",
                    "reason": (
                        "Positive language indicates "
                        "the yes value."
                    )
                }

        return None

    # ==============================================================
    # DUPLICATE HINT REMOVAL
    # ==============================================================

    def _remove_duplicate_hints(self, hints):

        unique_hints = []
        seen = set()

        for hint in hints:

            key = (
                hint.get("table"),
                hint.get("column"),
                hint.get("operator"),
                str(hint.get("value")).lower()
            )

            if key not in seen:
                seen.add(key)
                unique_hints.append(hint)

        return unique_hints

