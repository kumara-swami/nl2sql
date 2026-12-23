class SchemaManager:

    def __init__(self, schema: dict):
        self.schema = schema or {}

        # Relationship metadata is not a database table.
        self.relationships = self.schema.get(
            "_relationships",
            []
        )

    # --------------------------------------------------
    # GET ALL DATABASE TABLES
    # --------------------------------------------------

    def get_tables(self):

        return [
            table_name
            for table_name in self.schema.keys()
            if not table_name.startswith("_")
        ]

    # --------------------------------------------------
    # GET INDIVIDUAL TABLE SCHEMA
    # --------------------------------------------------

    def get_table_schema(self, table_name: str):

        return self.schema.get(table_name)

    # --------------------------------------------------
    # GET INFERRED RELATIONSHIPS
    # --------------------------------------------------

    def get_relationships(self):

        return self.relationships

    # --------------------------------------------------
    # GET COLUMNS OF A PARTICULAR TABLE
    # --------------------------------------------------

    def get_table_columns(self, table_name: str):

        table_info = self.get_table_schema(table_name)

        if not table_info:
            return []

        return table_info.get("columns", [])

    # --------------------------------------------------
    # GET ALL COLUMNS FROM ALL TABLES
    # --------------------------------------------------

    def get_all_columns(self):

        all_columns = {}

        for table_name in self.get_tables():

            all_columns[table_name] = [
                column["name"]
                for column in self.get_table_columns(table_name)
            ]

        return all_columns

    # --------------------------------------------------
    # FORMAT DATABASE SCHEMA FOR LLM
    # --------------------------------------------------

    def format_for_llm(self):

        formatted_schema = []

        formatted_schema.append(
            "DATABASE SCHEMA"
        )

        formatted_schema.append(
            "The database may contain multiple related tables."
        )

        formatted_schema.append("")

        # --------------------------------------------------
        # TABLES AND COLUMNS
        # --------------------------------------------------

        for table_name in self.get_tables():

            table_info = self.get_table_schema(table_name)

            if not table_info:
                continue

            formatted_schema.append(
                f"TABLE: {table_name}"
            )

            formatted_schema.append(
                "COLUMNS:"
            )

            for column in table_info.get("columns", []):

                column_name = column.get("name", "")
                normalized_name = column.get(
                    "normalized_name",
                    column_name.strip()
                )
                column_type = column.get("type", "UNKNOWN")

                formatted_schema.append(
                    f"- {column_name} "
                    f"(Type: {column_type})"
                )

                if normalized_name != column_name:

                    formatted_schema.append(
                        f"  Normalized name: {normalized_name}"
                    )

                if column.get("primary_key"):

                    formatted_schema.append(
                        "  Primary key: YES"
                    )

                sample_values = column.get(
                    "sample_values",
                    []
                )

                if sample_values:

                    formatted_schema.append(
                        "  Sample values: "
                        + ", ".join(
                            str(value)
                            for value in sample_values
                        )
                    )

            # --------------------------------------------------
            # ACTUAL FOREIGN KEYS
            # --------------------------------------------------

            foreign_keys = table_info.get(
                "foreign_keys",
                []
            )

            if foreign_keys:

                formatted_schema.append(
                    "FOREIGN KEY RELATIONSHIPS:"
                )

                for foreign_key in foreign_keys:

                    local_columns = foreign_key.get(
                        "column",
                        []
                    )

                    referenced_columns = foreign_key.get(
                        "references_column",
                        []
                    )

                    if not isinstance(local_columns, list):
                        local_columns = [local_columns]

                    if not isinstance(referenced_columns, list):
                        referenced_columns = [referenced_columns]

                    local_columns_text = ", ".join(
                        str(column)
                        for column in local_columns
                    )

                    referenced_columns_text = ", ".join(
                        str(column)
                        for column in referenced_columns
                    )

                    referenced_table = foreign_key.get(
                        "references_table",
                        "UNKNOWN"
                    )

                    formatted_schema.append(
                        f"- {table_name}.{local_columns_text} "
                        f"REFERENCES "
                        f"{referenced_table}.{referenced_columns_text}"
                    )

            formatted_schema.append("")

        # --------------------------------------------------
        # INFERRED RELATIONSHIPS BETWEEN TABLES
        # --------------------------------------------------

        if self.relationships:

            formatted_schema.append(
                "INFERRED TABLE RELATIONSHIPS"
            )

            formatted_schema.append(
                "These relationships are inferred from dataset values "
                "and are not necessarily declared foreign keys."
            )

            for relationship in self.relationships:

                left_table = relationship.get(
                    "left_table",
                    "UNKNOWN"
                )

                left_column = relationship.get(
                    "left_column",
                    "UNKNOWN"
                )

                right_table = relationship.get(
                    "right_table",
                    "UNKNOWN"
                )

                right_column = relationship.get(
                    "right_column",
                    "UNKNOWN"
                )

                relationship_type = relationship.get(
                    "relationship_type",
                    relationship.get("type", "inferred")
                )

                confidence = relationship.get(
                    "confidence",
                    "unknown"
                )

                cardinality = relationship.get(
                    "cardinality",
                    "unknown"
                )

                matching_values = relationship.get(
                    "matching_values",
                    0
                )

                overlap_score = relationship.get(
                    "overlap_score",
                    "unknown"
                )

                formatted_schema.append(
                    f"- {left_table}.{left_column} "
                    f"JOIN "
                    f"{right_table}.{right_column}"
                )

                formatted_schema.append(
                    f"  Relationship type: {relationship_type}"
                )

                formatted_schema.append(
                    f"  Confidence: {confidence}"
                )

                formatted_schema.append(
                    f"  Cardinality: {cardinality}"
                )

                formatted_schema.append(
                    f"  Matching values: {matching_values}"
                )

                formatted_schema.append(
                    f"  Overlap score: {overlap_score}"
                )

            formatted_schema.append("")

        # --------------------------------------------------
        # INSTRUCTIONS FOR THE LLM
        # --------------------------------------------------

        formatted_schema.append(
            "IMPORTANT SQL GENERATION RULES:"
        )

        formatted_schema.append(
            "1. Use only the tables and columns listed in this schema."
        )

        formatted_schema.append(
            "2. Generate JOIN queries when the user's question requires "
            "data from multiple related tables."
        )

        formatted_schema.append(
            "3. Prefer actual foreign-key relationships when available."
        )

        formatted_schema.append(
            "4. Inferred relationships are candidate JOIN paths, "
            "not guaranteed foreign keys."
        )

        formatted_schema.append(
            "5. Do not join tables merely because they contain "
            "columns with the same name."
        )

        formatted_schema.append(
            "6. Use the listed relationship columns when a JOIN "
            "is appropriate."
        )

        formatted_schema.append(
            "7. Use table aliases when joining multiple tables."
        )

        formatted_schema.append(
            "8. Qualify column names with table names or aliases "
            "when column names are ambiguous."
        )

        formatted_schema.append(
            "9. Never invent table names, column names, or relationships."
        )

        formatted_schema.append(
            "10. Preserve the exact column names shown in the schema, "
            "including spaces."
        )

        formatted_schema.append(
            "11. Generate read-only SELECT queries only."
        )

        return "\n".join(formatted_schema)