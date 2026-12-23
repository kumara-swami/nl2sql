from __future__ import annotations

import re
from typing import Any

from sqlalchemy import create_engine, inspect, text


class SchemaExtractor:
    """
    Extract database schema and infer conservative relationships
    between multiple uploaded datasets.
    """

    SAMPLE_LIMIT = 20
    RELATIONSHIP_SAMPLE_LIMIT = 5000
    MIN_OVERLAP_RATIO = 0.90
    MIN_UNIQUENESS_RATIO = 0.98

    def __init__(self, database_path: str):

        self.database_path = str(database_path)

        self.database_url = f"sqlite:///{self.database_path}"

        self.engine = create_engine(self.database_url)

    # ==================================================
    # EXTRACT COMPLETE DATABASE SCHEMA
    # ==================================================

    def extract(self) -> dict[str, Any]:

        inspector = inspect(self.engine)

        table_names = inspector.get_table_names()

        schema: dict[str, Any] = {}

        for table_name in table_names:

            columns = inspector.get_columns(table_name)

            pk_info = inspector.get_pk_constraint(table_name) or {}

            pk_columns = set(
                pk_info.get("constrained_columns") or []
            )

            foreign_keys = inspector.get_foreign_keys(table_name) or []

            table_columns = []

            for column in columns:

                column_name = column["name"]

                column_type = str(
                    column.get("type", "")
                )

                sample_values = self._get_sample_values(
                    table_name,
                    column_name
                )

                table_columns.append({

                    "name": column_name,

                    "normalized_name": self._normalize_identifier(
                        column_name
                    ),

                    "type": column_type,

                    "nullable": bool(
                        column.get("nullable", True)
                    ),

                    "primary_key": column_name in pk_columns,

                    "sample_values": sample_values

                })

            schema[table_name] = {

                "columns": table_columns,

                "foreign_keys": [

                    {
                        "column": (
                            foreign_key.get("constrained_columns") or []
                        ),

                        "references_table": (
                            foreign_key.get("referred_table")
                        ),

                        "references_column": (
                            foreign_key.get("referred_columns") or []
                        )
                    }

                    for foreign_key in foreign_keys

                ]

            }

        # Infer relationships separately from actual foreign keys.
        schema["_relationships"] = self._infer_relationships(
            table_names,
            schema
        )

        return schema

    # ==================================================
    # NORMALIZE COLUMN NAMES
    # ==================================================

    @staticmethod
    def _normalize_identifier(value: str) -> str:

        value = str(value).strip().casefold()

        return re.sub(
            r"[^a-z0-9]+",
            "",
            value
        )

    # ==================================================
    # NORMALIZE VALUES FOR COMPARISON
    # ==================================================

    @staticmethod
    def _normalize_value(value: Any) -> str | None:

        if value is None:
            return None

        normalized = str(value).strip().casefold()

        return normalized if normalized else None

    # ==================================================
    # SAFE SQL IDENTIFIER QUOTING
    # ==================================================

    def _quoted_identifier(self, identifier: str) -> str:

        return self.engine.dialect.identifier_preparer.quote(
            identifier
        )

    # ==================================================
    # GET SAMPLE VALUES FOR LLM
    # ==================================================

    def _get_sample_values(
        self,
        table_name: str,
        column_name: str
    ) -> list[str]:

        try:

            quoted_table = self._quoted_identifier(
                table_name
            )

            quoted_column = self._quoted_identifier(
                column_name
            )

            query = text(

                f"SELECT DISTINCT {quoted_column} "

                f"FROM {quoted_table} "

                f"WHERE {quoted_column} IS NOT NULL "

                f"LIMIT :sample_limit"

            )

            with self.engine.connect() as connection:

                rows = connection.execute(

                    query,

                    {
                        "sample_limit": self.SAMPLE_LIMIT
                    }

                ).fetchall()

            return [

                str(row[0])

                for row in rows

                if row[0] is not None

            ]

        except Exception:

            return []

    # ==================================================
    # GET COLUMN VALUES FOR RELATIONSHIP DETECTION
    # ==================================================

    def _get_column_values(
        self,
        table_name: str,
        column_name: str
    ) -> list[Any]:

        try:

            quoted_table = self._quoted_identifier(
                table_name
            )

            quoted_column = self._quoted_identifier(
                column_name
            )

            query = text(

                f"SELECT {quoted_column} "

                f"FROM {quoted_table} "

                f"WHERE {quoted_column} IS NOT NULL "

                f"LIMIT :value_limit"

            )

            with self.engine.connect() as connection:

                rows = connection.execute(

                    query,

                    {
                        "value_limit": self.RELATIONSHIP_SAMPLE_LIMIT
                    }

                ).fetchall()

            return [

                row[0]

                for row in rows

                if row[0] is not None

            ]

        except Exception:

            return []

    # ==================================================
    # CHECK DATA TYPE COMPATIBILITY
    # ==================================================

    @staticmethod
    def _types_compatible(
        left_type: str,
        right_type: str
    ) -> bool:

        numeric_tokens = (

            "INT",
            "REAL",
            "FLOAT",
            "DOUBLE",
            "NUMERIC",
            "DECIMAL"

        )

        left_type = left_type.upper()

        right_type = right_type.upper()

        left_numeric = any(

            token in left_type

            for token in numeric_tokens

        )

        right_numeric = any(

            token in right_type

            for token in numeric_tokens

        )

        # Numeric columns should only match numeric columns.
        if left_numeric != right_numeric:

            return False

        return True

    # ==================================================
    # CALCULATE RELATIONSHIP BETWEEN TWO COLUMNS
    # ==================================================

    def _analyze_column_relationship(
        self,
        left_table: str,
        left_column: dict[str, Any],
        right_table: str,
        right_column: dict[str, Any]
    ) -> dict[str, Any] | None:

        left_type = str(
            left_column.get("type", "")
        )

        right_type = str(
            right_column.get("type", "")
        )

        if not self._types_compatible(
            left_type,
            right_type
        ):

            return None

        left_values = self._get_column_values(

            left_table,

            left_column["name"]

        )

        right_values = self._get_column_values(

            right_table,

            right_column["name"]

        )

        if not left_values or not right_values:

            return None

        left_normalized = [

            self._normalize_value(value)

            for value in left_values

        ]

        right_normalized = [

            self._normalize_value(value)

            for value in right_values

        ]

        left_valid = [

            value

            for value in left_normalized

            if value is not None

        ]

        right_valid = [

            value

            for value in right_normalized

            if value is not None

        ]

        if not left_valid or not right_valid:

            return None

        left_set = set(left_valid)

        right_set = set(right_valid)

        if not left_set or not right_set:

            return None

        # Determine uniqueness.
        left_unique_ratio = (
            len(left_set) / len(left_valid)
        )

        right_unique_ratio = (
            len(right_set) / len(right_valid)
        )

        left_unique = (
            left_unique_ratio >= self.MIN_UNIQUENESS_RATIO
        )

        right_unique = (
            right_unique_ratio >= self.MIN_UNIQUENESS_RATIO
        )

        # Neither column is sufficiently unique.
        # Avoid unreliable many-to-many relationships.
        if not left_unique and not right_unique:

            return None

        matching_values = left_set.intersection(
            right_set
        )

        if not matching_values:

            return None

        left_coverage = (
            len(matching_values) / len(left_set)
        )

        right_coverage = (
            len(matching_values) / len(right_set)
        )

        # --------------------------------------------------
        # ONE-TO-ONE RELATIONSHIP
        # --------------------------------------------------

        if left_unique and right_unique:

            if (
                left_coverage < self.MIN_OVERLAP_RATIO
                or right_coverage < self.MIN_OVERLAP_RATIO
            ):

                return None

            cardinality = "one-to-one"

            relationship_direction = "bidirectional"

            overlap_score = min(
                left_coverage,
                right_coverage
            )

        # --------------------------------------------------
        # LEFT TABLE IS PARENT
        # RIGHT TABLE IS CHILD
        # --------------------------------------------------

        elif left_unique:

            # Every right-side value should exist on the left.
            if right_coverage < self.MIN_OVERLAP_RATIO:

                return None

            cardinality = "one-to-many"

            relationship_direction = "left-to-right"

            overlap_score = right_coverage

        # --------------------------------------------------
        # RIGHT TABLE IS PARENT
        # LEFT TABLE IS CHILD
        # --------------------------------------------------

        else:

            # Every left-side value should exist on the right.
            if left_coverage < self.MIN_OVERLAP_RATIO:

                return None

            cardinality = "many-to-one"

            relationship_direction = "right-to-left"

            overlap_score = left_coverage

        return {

            "left_table": left_table,

            "left_column": left_column["name"],

            "right_table": right_table,

            "right_column": right_column["name"],

            "relationship_type": "inferred_candidate",

            "confidence": "high",

            "cardinality": cardinality,

            "direction": relationship_direction,

            "matching_values": len(matching_values),

            "overlap_score": round(
                overlap_score,
                3
            ),

            "left_unique_ratio": round(
                left_unique_ratio,
                3
            ),

            "right_unique_ratio": round(
                right_unique_ratio,
                3
            ),

            "verified": False,

            "note": (

                "Inferred from matching normalized column names, "
                "compatible data types, matching values, and "
                "column uniqueness. This is a candidate relationship, "
                "not a declared foreign key."

            )

        }

    # ==================================================
    # INFER RELATIONSHIPS BETWEEN ALL TABLES
    # ==================================================

    def _infer_relationships(
        self,
        table_names: list[str],
        schema: dict[str, Any]
    ) -> list[dict[str, Any]]:

        relationships = []

        columns_by_table = {}

        # Collect columns from every table.
        for table_name in table_names:

            columns_by_table[table_name] = (

                schema[table_name].get(
                    "columns",
                    []
                )

            )

        # Compare every pair of tables.
        for index, left_table in enumerate(table_names):

            for right_table in table_names[index + 1:]:

                left_columns = columns_by_table[left_table]

                right_columns = columns_by_table[right_table]

                for left_column in left_columns:

                    left_name = left_column.get(
                        "normalized_name",
                        ""
                    )

                    if not left_name:

                        continue

                    for right_column in right_columns:

                        right_name = right_column.get(
                            "normalized_name",
                            ""
                        )

                        # Only compare columns with matching
                        # normalized names.
                        if left_name != right_name:

                            continue

                        relationship = self._analyze_column_relationship(

                            left_table,

                            left_column,

                            right_table,

                            right_column

                        )

                        if relationship:

                            relationships.append(
                                relationship
                            )

        return relationships


# ======================================================
# PUBLIC FUNCTION USED BY MAIN APPLICATION
# ======================================================

def extract_schema(database_path: str) -> dict[str, Any]:

    extractor = SchemaExtractor(database_path)

    try:

        return extractor.extract()

    finally:

        extractor.engine.dispose()