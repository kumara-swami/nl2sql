from pathlib import Path
import re

import sqlglot
from sqlglot import exp

from fastapi import FastAPI, File, UploadFile, HTTPException
from fastapi.openapi.utils import get_openapi
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from dataset.uploader import save_uploaded_file
from dataset.processor import process_dataset

from database.database_manager import (
    create_database,
    get_database_engine,
    generate_table_name,
    add_dataset_table,
)
from database.schema_extractor import extract_schema

from schema.schema_manager import SchemaManager

from language.query_processor import QueryProcessor

from conversation.conversation_manager import ConversationManager
from conversation.context_resolver import ContextResolver

from llm.prompt_builder import PromptBuilder
from llm.qwen_client import QwenClient

from sql.sql_validator import SQLValidator
from intelligence.schema_analyzer import SchemaAnalyzer
from intelligence.question_analyzer import QuestionAnalyzer
from intelligence.query_planner import QueryPlanner
from sql.sql_validation_gate import SQLValidationGate
from sql.sql_generator import SQLGenerator
from sql.sql_corrector import SQLCorrector
from execution.query_executor import QueryExecutor as SafeQueryExecutor
from verification.result_verifier import ResultVerifier
from verification.answer_generator import AnswerGenerator


from result.result_processor import ResultProcessor

from explanation.sql_explainer import SQLExplainer

from visualization.visualization_engine import VisualizationEngine


# ================================================================
# FASTAPI APPLICATION
# ================================================================

app = FastAPI(
    title="Natural Language to SQL System",
    description=(
        "Multilingual and conversational Natural Language "
        "to SQL system using Qwen 2.5."
    ),
    version="1.0.0",
)


# ================================================================
# CORS CONFIGURATION
# ================================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ================================================================
# GLOBAL COMPONENTS
# ================================================================

conversation_manager = ConversationManager()
qwen_client = QwenClient()

current_database_path = None
current_schema = None
current_schema_profile = None


# ================================================================
# PHASE 1: DYNAMIC SCHEMA PROFILE
# ================================================================

def _refresh_schema_profile():
    """Build the Phase 1 profile without changing the public schema shape."""
    global current_schema_profile
    if current_database_path is None or current_schema is None:
        current_schema_profile = None
        return None
    analyzer = SchemaAnalyzer(str(current_database_path))
    try:
        current_schema_profile = analyzer.analyze(existing_schema=current_schema)
    finally:
        analyzer.close()
    return current_schema_profile


# ================================================================
# DATASET-AGNOSTIC NORMALIZATION
# ================================================================

def _normalize_column_term(value: str) -> str:
    value = str(value).strip().casefold()
    value = re.sub(r"[^a-z0-9]+", " ", value)

    return " ".join(value.split())


def _singularize_term(term: str) -> str:
    if len(term) > 4 and term.endswith("ies"):
        return term[:-3] + "y"

    if (
        len(term) > 3
        and term.endswith("s")
        and not term.endswith(("ss", "us", "is"))
    ):
        return term[:-1]

    return term


def _get_schema_columns(schema: dict) -> list[str]:
    """
    Extract actual database column names from the schema.

    Supports:
        {
            "dataset": {
                "columns": [
                    {"name": "NAME ", "type": "TEXT"}
                ]
            }
        }

    Also supports dictionary-based table and column definitions.
    """

    columns = []

    if not isinstance(schema, dict):
        return columns

    tables_container = schema.get("tables")

    if isinstance(tables_container, dict):
        table_entries = tables_container.values()
    elif isinstance(tables_container, list):
        table_entries = tables_container
    else:
        table_entries = schema.values()

    for table_info in table_entries:
        if not isinstance(table_info, dict):
            continue

        table_columns = table_info.get("columns", [])

        if isinstance(table_columns, dict):
            for column_name, column_info in table_columns.items():
                if isinstance(column_name, str) and column_name.strip():
                    columns.append(column_name)

                if isinstance(column_info, dict):
                    nested_name = column_info.get("name")

                    if (
                        isinstance(nested_name, str)
                        and nested_name.strip()
                    ):
                        columns.append(nested_name)

            continue

        if not isinstance(table_columns, list):
            continue

        for column in table_columns:
            if isinstance(column, str):
                if column.strip():
                    columns.append(column)

            elif isinstance(column, dict):
                name = (
                    column.get("name")
                    or column.get("column_name")
                )

                if isinstance(name, str) and name.strip():
                    columns.append(name)

    return list(dict.fromkeys(columns))


def _quote_identifier(identifier: str) -> str:
    return '"' + str(identifier).replace('"', '""') + '"'


# ================================================================
# SQL COLUMN IDENTIFIER NORMALIZATION
# ================================================================

def _normalize_sql_column_identifiers(
    sql: str,
    schema: dict,
) -> str:
    """
    Normalize generated SQL column references using table-aware
    schema resolution.

    Supports single-table queries, multi-table JOINs, table aliases,
    trailing-space column names, and identifiers containing spaces
    or special characters.

    Ambiguous unqualified column references are deliberately left
    unchanged so schema validation can reject them.
    """

    if not sql or not schema:
        return sql

    available_tables = {
        table_name: table_info
        for table_name, table_info in schema.items()
        if (
            isinstance(table_name, str)
            and not table_name.startswith("_")
            and isinstance(table_info, dict)
            and isinstance(table_info.get("columns"), list)
        )
    }

    if not available_tables:
        return sql

    try:
        parsed = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return sql

    cte_names = {
        cte.alias_or_name
        for cte in parsed.find_all(exp.CTE)
        if cte.alias_or_name
    }

    table_aliases = {}
    referenced_tables = set()

    for table in parsed.find_all(exp.Table):
        table_name = table.name
        alias = table.alias_or_name

        if table_name in cte_names:
            continue

        if table_name in available_tables:
            referenced_tables.add(table_name)
            table_aliases[table_name] = table_name
            table_aliases[alias] = table_name

    def get_matching_column(column_name, table_name):
        table_info = available_tables.get(table_name)
        if not table_info:
            return None

        actual_columns = [
            column.get("name")
            for column in table_info.get("columns", [])
            if isinstance(column, dict)
            and isinstance(column.get("name"), str)
        ]

        # Exact match takes precedence, including trailing spaces.
        if column_name in actual_columns:
            return column_name

        normalized_target = _normalize_column_term(column_name)
        matches = [
            actual_name
            for actual_name in actual_columns
            if _normalize_column_term(actual_name) == normalized_target
        ]

        return matches[0] if len(matches) == 1 else None

    changed = False

    for column in parsed.find_all(exp.Column):
        current_name = column.name

        if not current_name or current_name == "*":
            continue

        qualifier = column.table

        if qualifier:
            actual_table = table_aliases.get(qualifier, qualifier)

            if actual_table not in available_tables:
                continue

            actual_name = get_matching_column(current_name, actual_table)

        else:
            candidates = []

            for table_name in referenced_tables:
                candidate = get_matching_column(current_name, table_name)
                if candidate is not None:
                    candidates.append((table_name, candidate))

            # Never guess when a column exists in multiple referenced tables.
            if len(candidates) != 1:
                continue

            actual_name = candidates[0][1]

        if actual_name is None or actual_name == current_name:
            continue

        must_quote = (
            actual_name != actual_name.strip()
            or not actual_name.replace("_", "").isalnum()
            or actual_name.casefold() != actual_name
        )

        column.set(
            "this",
            exp.Identifier(this=actual_name, quoted=must_quote),
        )
        changed = True

    if not changed:
        return sql

    return parsed.sql(dialect="sqlite")
# ================================================================
# SQL STRING-LITERAL NORMALIZATION
# ================================================================

def _normalize_sql_string_literals(
    sql: str,
    schema: dict,
    semantic_hints: list,
) -> str:
    """
    Convert double-quoted categorical values to SQL string literals.

    In multi-table queries, resolve the compared column through its table
    alias. If a hint does not identify a table and the column name occurs in
    multiple tables, leave the SQL unchanged rather than guessing.
    """
    if not sql or not semantic_hints or not isinstance(schema, dict):
        return sql

    try:
        parsed = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return sql

    table_schemas = {
        table_name: table_info
        for table_name, table_info in schema.items()
        if isinstance(table_name, str)
        and not table_name.startswith("_")
        and isinstance(table_info, dict)
        and isinstance(table_info.get("columns"), list)
    }

    column_tables = {}
    for table_name, table_info in table_schemas.items():
        for column in table_info.get("columns", []):
            if isinstance(column, dict) and isinstance(column.get("name"), str):
                key = _normalize_column_term(column["name"])
                column_tables.setdefault(key, set()).add(table_name)

    cte_names = {
        cte.alias_or_name for cte in parsed.find_all(exp.CTE) if cte.alias_or_name
    }
    table_aliases = {}
    referenced_tables = set()
    for table in parsed.find_all(exp.Table):
        table_name = table.name
        if table_name in cte_names:
            continue
        if table_name in table_schemas:
            referenced_tables.add(table_name)
            table_aliases[table_name] = table_name
            table_aliases[table.alias_or_name] = table_name

    known_values = {}
    for hint in semantic_hints:
        if not isinstance(hint, dict) or hint.get("type") != "categorical_value":
            continue
        column_name = hint.get("column")
        value = hint.get("value")
        if not isinstance(column_name, str) or value is None:
            continue

        normalized_column = _normalize_column_term(column_name)
        hint_table = hint.get("table") or hint.get("table_name")

        if isinstance(hint_table, str):
            if hint_table not in table_schemas:
                continue
            key = (hint_table, normalized_column)
        else:
            candidate_tables = column_tables.get(normalized_column, set())
            # A table-less hint is safe only when the column is unique in
            # the full schema and present in the query's referenced tables.
            if len(candidate_tables) != 1:
                continue
            only_table = next(iter(candidate_tables))
            if only_table not in referenced_tables:
                continue
            key = (only_table, normalized_column)

        known_values.setdefault(key, set()).add(str(value).casefold())

    if not known_values:
        return sql

    changed = False
    for comparison in parsed.find_all((exp.EQ, exp.NEQ)):
        left = comparison.this
        right = comparison.expression
        if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
            continue
        if not isinstance(right.this, exp.Identifier) or not right.this.args.get("quoted", False):
            continue

        normalized_column = _normalize_column_term(left.name)
        qualifier = left.table
        if qualifier:
            actual_table = table_aliases.get(qualifier, qualifier)
            candidate_tables = {actual_table} if actual_table in referenced_tables else set()
        else:
            candidate_tables = {
                table_name for table_name in referenced_tables
                if normalized_column in {
                    _normalize_column_term(column.get("name", ""))
                    for column in table_schemas[table_name].get("columns", [])
                    if isinstance(column, dict)
                }
            }

        if len(candidate_tables) != 1:
            continue
        table_name = next(iter(candidate_tables))
        allowed_values = known_values.get((table_name, normalized_column), set())
        possible_value = right.name
        if possible_value.casefold() in allowed_values:
            comparison.set("expression", exp.Literal.string(possible_value))
            changed = True

    return parsed.sql(dialect="sqlite") if changed else sql


# ================================================================
# COMBINED SQL NORMALIZATION
# ================================================================

def _normalize_generated_sql(
    sql: str,
    schema: dict,
    semantic_hints: list,
) -> str:
    """
    Apply categorical-value and column-identifier normalization
    before SQL validation.
    """

    sql = _normalize_sql_string_literals(
        sql=sql,
        schema=schema,
        semantic_hints=semantic_hints,
    )

    sql = _normalize_sql_column_identifiers(
        sql=sql,
        schema=schema,
    )

    return sql

# ================================================================
# AGGREGATION INTENT VALIDATION
# ================================================================

def _detect_aggregation_intent(question: str) -> dict | None:
    """
    Detect explicit aggregation requests without assuming
    any particular dataset or column names.
    """

    if not question:
        return None

    question = _normalize_column_term(question)

    # COUNT must be checked before SUM because queries such as
    # "total number of records" request a count.
    if (
        re.search(r"\bhow many\b", question)
        or re.search(r"\bcount\b", question)
        or re.search(
            r"\b(number of|total number of)\s+(records|rows|entries)\b",
            question,
        )
    ):
        return {"operation": "COUNT"}

    if re.search(r"\b(average|avg|mean)\b", question):
        return {"operation": "AVG"}

    if re.search(r"\b(sum|summation)\b", question):
        return {"operation": "SUM"}

    if re.search(
        r"\b(maximum|max|highest|largest|greatest)\b",
        question,
    ):
        return {"operation": "MAX"}

    if re.search(
        r"\b(minimum|min|lowest|smallest)\b",
        question,
    ):
        return {"operation": "MIN"}

    return None


def _resolve_aggregation_column(
    question: str,
    schema: dict,
) -> str | None:
    """
    Resolve the requested aggregation column from the current
    dataset schema. Never hardcode dataset-specific columns.
    """

    normalized_question = _normalize_column_term(question)
    candidates = []

    for column_name in _get_schema_columns(schema):
        normalized_column = _normalize_column_term(column_name)

        if not normalized_column:
            continue

        # Match the complete column name, not a partial word.
        pattern = (
            r"(?<![a-z0-9])"
            + re.escape(normalized_column)
            + r"(?![a-z0-9])"
        )

        if re.search(pattern, normalized_question):
            candidates.append(column_name)

    if not candidates:
        return None

    # Prefer the longest matching column name.
    candidates.sort(
        key=lambda name: len(
            _normalize_column_term(name)
        ),
        reverse=True,
    )

    longest_length = len(
        _normalize_column_term(candidates[0])
    )

    best_candidates = [
        name
        for name in candidates
        if len(_normalize_column_term(name)) == longest_length
    ]

    # Do not guess when equally specific column names are ambiguous.
    if len(best_candidates) != 1:
        return None

    return best_candidates[0]


def _validate_aggregation_intent(
    sql: str,
    question: str,
    schema: dict,
) -> dict:
    """
    Verify that generated SQL performs the aggregation requested
    by the user and, when identifiable, uses the requested column.
    """

    intent = _detect_aggregation_intent(question)

    # Ordinary queries do not need aggregation validation.
    if intent is None:
        return {
            "valid": True,
            "error": None,
        }

    operation = intent["operation"]

    try:
        parsed = sqlglot.parse_one(
            sql,
            read="sqlite",
        )
    except Exception as error:
        return {
            "valid": False,
            "error": (
                "Could not parse SQL while validating aggregation: "
                + str(error)
            ),
        }

    if not isinstance(parsed, exp.Select):
        return {
            "valid": False,
            "error": (
                f"The question requests {operation} aggregation, "
                "but the generated SQL is not a SELECT statement."
            ),
        }

    aggregate_classes = {
        "AVG": exp.Avg,
        "SUM": exp.Sum,
        "COUNT": exp.Count,
        "MAX": exp.Max,
        "MIN": exp.Min,
    }

    aggregate_class = aggregate_classes[operation]

    matching_aggregates = []

    # Inspect SELECT expressions only. An aggregate elsewhere in
    # the query must not satisfy the requested SELECT operation.
    for select_expression in parsed.expressions:
        for node in select_expression.walk():
            if isinstance(node, aggregate_class):
                matching_aggregates.append(node)

    if not matching_aggregates:
        return {
            "valid": False,
            "error": (
                f"The user explicitly requested {operation} "
                f"aggregation, but the generated SELECT clause "
                f"does not contain {operation}(). Correct the SQL "
                "while preserving the applicable filters."
            ),
        }

    # COUNT(*) is acceptable for record-counting questions.
    if operation == "COUNT":
        return {
            "valid": True,
            "error": None,
        }

    requested_column = _resolve_aggregation_column(
        question,
        schema,
    )

    # If a column cannot be identified unambiguously, validate the
    # aggregation function without guessing the target column.
    if requested_column is None:
        return {
            "valid": True,
            "error": None,
        }

    normalized_requested = _normalize_column_term(
        requested_column
    )

    for aggregate in matching_aggregates:
        for column in aggregate.find_all(exp.Column):
            normalized_actual = _normalize_column_term(
                column.name
            )

            if normalized_actual == normalized_requested:
                return {
                    "valid": True,
                    "error": None,
                }

    return {
        "valid": False,
        "error": (
            f"The question requests {operation} aggregation for "
            f"column '{requested_column}', but the generated SQL "
            "does not aggregate that column. Use the correct column "
            "from the current dataset schema and preserve filters."
        ),
    }

# ================================================================
# REQUESTED PROJECTION DETECTION
# ================================================================

def _get_requested_projection(
    question: str,
    schema: dict,
) -> list[str]:

    if not question:
        return []

    projection_text = re.split(
        r"\b(?:where|whose|having)\b",
        question,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]

    normalized_projection = _normalize_column_term(
        projection_text
    )

    question_terms = {
        _singularize_term(term)
        for term in normalized_projection.split()
    }

    if not question_terms:
        return []

    projection_cues = {
        "only",
        "column",
        "columns",
        "field",
        "fields",
        "name",
        "names",
        "display",
        "show",
        "list",
        "select",
        "return",
        "include",
        "including",
        "their",
        "its",
        "what",
        "which",
        "give",
    }

    if not question_terms.intersection(projection_cues):
        return []

    aggregation_cues = {
        "count",
        "number",
        "average",
        "avg",
        "sum",
        "total",
        "maximum",
        "minimum",
        "max",
        "min",
        "median",
        "group",
        "grouped",
    }

    if question_terms.intersection(aggregation_cues):
        return []

    requested_columns = []

    for column_name in _get_schema_columns(schema):
        normalized_column = _normalize_column_term(
            column_name
        )

        column_terms = normalized_column.split()

        if not column_terms:
            continue

        if all(
            _singularize_term(term) in question_terms
            for term in column_terms
        ):
            requested_columns.append(column_name)

    return requested_columns


# ================================================================
# REQUESTED PROJECTION VALIDATION
# ================================================================

def _validate_requested_projection(
    sql: str,
    requested_columns: list[str],
) -> dict:

    if not requested_columns:
        return {
            "valid": True,
            "error": None,
            "requested_columns": [],
            "selected_columns": [],
        }

    try:
        parsed = sqlglot.parse_one(
            sql,
            read="sqlite",
        )
    except Exception as error:
        return {
            "valid": False,
            "error": str(error),
            "requested_columns": requested_columns,
            "selected_columns": [],
        }

    if not isinstance(parsed, exp.Select):
        return {
            "valid": False,
            "error": "The query is not a SELECT statement.",
            "requested_columns": requested_columns,
            "selected_columns": [],
        }

    selected_columns = []

    for expression in parsed.expressions:
        if expression.find(exp.Star) is not None:
            return {
                "valid": False,
                "error": (
                    "The query uses SELECT * when specific "
                    "columns were requested."
                ),
                "requested_columns": requested_columns,
                "selected_columns": ["*"],
            }

        if isinstance(expression, exp.Alias):
            expression = expression.this

        if isinstance(expression, exp.Column):
            selected_columns.append(expression.name)
        else:
            selected_columns.append(
                expression.sql(dialect="sqlite")
            )

    requested_normalized = [
        _normalize_column_term(column)
        for column in requested_columns
    ]

    selected_normalized = [
        _normalize_column_term(column)
        for column in selected_columns
    ]

    if (
        len(requested_normalized) != len(selected_normalized)
        or set(requested_normalized) != set(selected_normalized)
    ):
        return {
            "valid": False,
            "error": (
                "The selected columns do not exactly match "
                "the requested columns. "
                f"Requested: {requested_columns}. "
                f"Selected: {selected_columns}."
            ),
            "requested_columns": requested_columns,
            "selected_columns": selected_columns,
        }

    return {
        "valid": True,
        "error": None,
        "requested_columns": requested_columns,
        "selected_columns": selected_columns,
    }


# ================================================================
# SCHEMA-DRIVEN PROJECTION FALLBACK
# ================================================================

def _build_projection_fallback(
    generated_sql: str,
    requested_columns: list[str],
    schema: dict,
) -> str | None:
    """
    Repair the SELECT projection from the active schema while preserving
    the generated FROM/JOIN/WHERE clauses. Supports simple multi-table
    SELECT statements; ambiguous columns are not guessed except that a
    duplicated requested column is resolved to the base table when that
    table contains it.
    """

    if not requested_columns:
        return None

    try:
        parsed = sqlglot.parse_one(
            generated_sql,
            read="sqlite",
        )
    except Exception:
        return None

    if not isinstance(parsed, exp.Select):
        return None

    if (
        parsed.args.get("with_") is not None
        or parsed.args.get("group") is not None
        or parsed.args.get("having") is not None
        or parsed.args.get("distinct")
        or parsed.find(exp.Subquery) is not None
    ):
        return None

    from_clause = parsed.args.get("from_")
    if from_clause is None or not isinstance(from_clause.this, exp.Table):
        return None

    # Resolve only tables actually referenced by this SELECT.
    referenced_tables = []
    for table_node in parsed.find_all(exp.Table):
        table_name = table_node.name
        if not table_name or table_name not in schema:
            continue
        alias = table_node.alias_or_name
        if not any(item["table"] == table_name for item in referenced_tables):
            referenced_tables.append({
                "table": table_name,
                "alias": alias,
                "columns": [
                    column.get("name")
                    for column in schema[table_name].get("columns", [])
                    if isinstance(column, dict) and isinstance(column.get("name"), str)
                ],
            })

    if not referenced_tables:
        return None

    base_table_name = from_clause.this.name
    base_table = next(
        (item for item in referenced_tables if item["table"] == base_table_name),
        None,
    )
    if base_table is None:
        return None

    resolved_expressions = []

    for requested_name in requested_columns:
        normalized = _normalize_column_term(requested_name)
        matches = []

        for table_info in referenced_tables:
            for actual_name in table_info["columns"]:
                if _normalize_column_term(actual_name) == normalized:
                    matches.append((table_info, actual_name))

        if not matches:
            return None

        if len(matches) == 1:
            selected_table, actual_name = matches[0]
        else:
            # For a duplicated requested field such as patient NAME,
            # prefer the driving/base table. Never pick an arbitrary
            # joined table when the base table does not contain it.
            base_matches = [
                match for match in matches
                if match[0]["table"] == base_table_name
            ]
            if len(base_matches) != 1:
                return None
            selected_table, actual_name = base_matches[0]

        resolved_expressions.append(
            exp.column(
                actual_name,
                table=selected_table["alias"],
                quoted=True,
            )
        )

    parsed.set("expressions", resolved_expressions)
    return parsed.sql(dialect="sqlite")

# ================================================================
# DETERMINISTIC SQL REPAIR
# ================================================================

def _build_deterministic_sql_repair(
    generated_sql: str,
    requested_columns: list[str],
    schema: dict,
    resolved_context: dict,
) -> str | None:
    """
    Repair a simple, single-table SELECT query using the active
    schema and the authoritative conditions from ContextResolver.

    Unsupported query structures are not modified.
    """

    try:
        parsed = sqlglot.parse_one(
            generated_sql,
            read="sqlite",
        )
    except Exception:
        return None

    if not isinstance(parsed, exp.Select):
        return None

    if (
        parsed.args.get("with_") is not None
        or parsed.args.get("joins")
        or parsed.args.get("group") is not None
        or parsed.args.get("having") is not None
        or parsed.args.get("distinct")
        or parsed.find(exp.Subquery) is not None
    ):
        return None

    from_clause = parsed.args.get("from_")

    if (
        from_clause is None
        or not isinstance(from_clause.this, exp.Table)
    ):
        return None

    merged_conditions = resolved_context.get(
        "merged_conditions",
        [],
    )

    if not isinstance(merged_conditions, list):
        return None

    columns_by_normalized_name = {}

    for actual_name in _get_schema_columns(schema):
        normalized = _normalize_column_term(actual_name)

        columns_by_normalized_name.setdefault(
            normalized,
            [],
        ).append(actual_name)

    resolved_expressions = []

    for condition_text in merged_conditions:
        if not isinstance(condition_text, str):
            return None

        condition_text = condition_text.strip()

        if not condition_text:
            continue

        try:
            condition = sqlglot.parse_one(
                condition_text,
                read="sqlite",
            )
        except Exception:
            return None

        if not isinstance(
            condition,
            (
                exp.EQ,
                exp.NEQ,
                exp.GT,
                exp.GTE,
                exp.LT,
                exp.LTE,
            ),
        ):
            return None

        for column in condition.find_all(exp.Column):
            normalized = _normalize_column_term(column.name)

            matches = columns_by_normalized_name.get(
                normalized,
                [],
            )

            if len(matches) != 1:
                return None

            column.set(
                "this",
                exp.Identifier(
                    this=matches[0],
                    quoted=True,
                ),
            )

        resolved_expressions.append(condition)

    # Resolve requested projection columns against the actual schema.
    exact_requested_columns = []

    for requested_name in requested_columns:
        normalized = _normalize_column_term(requested_name)

        matches = columns_by_normalized_name.get(
            normalized,
            [],
        )

        if len(matches) != 1:
            return None

        exact_requested_columns.append(matches[0])

    # The resolver's merged conditions represent the final filter state.
    # Replace the existing WHERE clause instead of appending to it.
    if resolved_expressions:
        combined = resolved_expressions[0]

        for condition in resolved_expressions[1:]:
            combined = exp.and_(
                combined,
                condition,
            )

        parsed.set(
            "where",
            exp.Where(this=combined),
        )
    elif resolved_context.get("is_follow_up"):
        # An empty resolved filter list must not silently leave stale
        # filters behind when the resolver explicitly returns no filters.
        parsed.set("where", None)

    # Repair the projection only when specific columns were requested.
    if exact_requested_columns:
        parsed.set(
            "expressions",
            [
                exp.column(name, quoted=True)
                for name in exact_requested_columns
            ],
        )

    repaired_sql = parsed.sql(dialect="sqlite")

    try:
        repaired = sqlglot.parse_one(
            repaired_sql,
            read="sqlite",
        )
    except Exception:
        return None

    if not isinstance(repaired, exp.Select):
        return None

    return repaired_sql


# ================================================================
# AUTHORITATIVE CONDITION ENFORCEMENT
# ================================================================

def _enforce_resolved_conditions(
    generated_sql: str,
    schema: dict,
    resolved_context: dict,
) -> str | None:
    """
    Apply ContextResolver's final WHERE conditions to a supported,
    simple single-table SELECT statement.

    Returns None when the SQL or condition structure is unsupported.
    """

    if not isinstance(resolved_context, dict):
        return None

    if not resolved_context.get("is_follow_up", False):
        return None

    merged_conditions = resolved_context.get("merged_conditions")

    if not isinstance(merged_conditions, list):
        return None

    try:
        parsed = sqlglot.parse_one(
            generated_sql,
            read="sqlite",
        )
    except Exception:
        return None

    if not isinstance(parsed, exp.Select):
        return None

    # Avoid changing complex SQL structures.
    if (
        parsed.args.get("with_") is not None
        or parsed.args.get("joins")
        or parsed.args.get("group") is not None
        or parsed.args.get("having") is not None
        or parsed.args.get("distinct")
        or parsed.find(exp.Subquery) is not None
        or parsed.find(exp.Union) is not None
    ):
        return None

    from_clause = parsed.args.get("from_")

    if (
        from_clause is None
        or not isinstance(from_clause.this, exp.Table)
    ):
        return None

    # Build an unambiguous lookup from normalized column names to
    # their exact database identifiers.
    columns_by_normalized_name = {}

    for actual_name in _get_schema_columns(schema):
        normalized = _normalize_column_term(actual_name)

        columns_by_normalized_name.setdefault(
            normalized,
            [],
        ).append(actual_name)

    resolved_expressions = []

    for condition_text in merged_conditions:
        if not isinstance(condition_text, str):
            return None

        condition_text = condition_text.strip()

        if not condition_text:
            continue

        try:
            condition = sqlglot.parse_one(
                condition_text,
                read="sqlite",
            )
        except Exception:
            return None

        # Only allow basic comparisons from the resolver.
        if not isinstance(
            condition,
            (
                exp.EQ,
                exp.NEQ,
                exp.GT,
                exp.GTE,
                exp.LT,
                exp.LTE,
            ),
        ):
            return None

        for column in condition.find_all(exp.Column):
            normalized = _normalize_column_term(column.name)

            matches = columns_by_normalized_name.get(
                normalized,
                [],
            )

            # Do not guess when the schema match is ambiguous.
            if len(matches) != 1:
                return None

            column.set(
                "this",
                exp.Identifier(
                    this=matches[0],
                    quoted=True,
                ),
            )

        resolved_expressions.append(condition)

    # Conditions returned by ContextResolver are authoritative.
    # Do not append the old WHERE conditions, since doing so could
    # reintroduce a condition the user explicitly replaced.
    if resolved_expressions:
        combined = resolved_expressions[0]

        for condition in resolved_expressions[1:]:
            combined = exp.and_(
                combined,
                condition,
            )

        parsed.set(
            "where",
            exp.Where(this=combined),
        )
    else:
        parsed.set("where", None)

    return parsed.sql(dialect="sqlite")


# ================================================================
# QUERY REQUEST MODEL
# ================================================================

class QueryRequest(BaseModel):
    query: str | None = None
    question: str | None = None

    def get_question(self):
        if self.query and self.query.strip():
            return self.query.strip()

        if self.question and self.question.strip():
            return self.question.strip()

        return ""


# ================================================================
# ROOT ENDPOINT
# ================================================================

@app.get("/")
def root():
    return {
        "message": "Natural Language to SQL system is running.",
        "status": "active",
    }


# ================================================================
# UPLOAD DATASET
# ================================================================

@app.post("/upload")
async def upload_dataset(file: UploadFile = File(...)):
    global current_database_path
    global current_schema

    try:
        if not file.filename:
            raise ValueError("Filename is missing.")

        file_path = save_uploaded_file(file)
        extension = Path(file.filename).suffix.lower()

        dataframe, information = process_dataset(
            str(file_path),
            extension,
        )

        database_path, engine = create_database(
            dataframe,
            table_name="dataset",
        )

        current_database_path = database_path
        current_schema = extract_schema(str(database_path))
        _refresh_schema_profile()

        schema_manager = SchemaManager(current_schema)

        conversation_manager.clear_history()

        return {
            "success": True,
            "message": "Dataset uploaded and processed successfully.",
            "filename": file.filename,
            "dataset": {
                "filename": file.filename,
                "rows": information["rows"],
                "columns": information["columns"],
                "column_names": information["column_names"],
                "data_types": information["data_types"],
                "missing_values": information["missing_values"],
            },
            "database": {
                "path": str(database_path),
                "table": "dataset",
            },
            "schema": current_schema,
            "tables": schema_manager.get_tables(),
        }

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Dataset processing failed: {error}",
        )


# ================================================================
# UPLOAD MULTIPLE DATASETS
# ================================================================

@app.post("/upload-multiple")
async def upload_multiple_datasets(files: list[UploadFile] = File(...)):
    """
    Upload multiple CSV/Excel files into separate tables in the
    same SQLite database. Table names are derived from filenames.
    """
    global current_database_path
    global current_schema

    if not files:
        raise HTTPException(
            status_code=400,
            detail="Please select at least one CSV or Excel file.",
        )

    prepared_datasets = []
    created_tables = []
    database_path = None

    try:
        # Validate and process every file before writing any table.
        for upload_file in files:
            if not upload_file.filename:
                raise ValueError("One of the uploaded files has no filename.")

            extension = Path(upload_file.filename).suffix.lower()
            if extension not in {".csv", ".xlsx", ".xls"}:
                raise ValueError(
                    f"Unsupported file format for '{upload_file.filename}'. "
                    "Upload CSV, XLSX, or XLS files only."
                )

            file_path = save_uploaded_file(upload_file)
            dataframe, information = process_dataset(
                str(file_path),
                extension,
            )

            if dataframe.empty:
                raise ValueError(
                    f"Dataset '{upload_file.filename}' contains no records."
                )

            prepared_datasets.append({
                "filename": upload_file.filename,
                "dataframe": dataframe,
                "information": information,
            })

        if not prepared_datasets:
            raise ValueError("No valid datasets were provided.")

        # Every upload request starts with a clean database.
        # All files have already been validated and processed above, so
        # clearing happens only after the complete upload batch is ready.
        engine = get_database_engine()

        from sqlalchemy import inspect
        inspector = inspect(engine)
        existing_tables = [
            table_name
            for table_name in inspector.get_table_names()
            if not table_name.startswith("sqlite_")
        ]

        if existing_tables:
            with engine.begin() as connection:
                preparer = engine.dialect.identifier_preparer
                for old_table in existing_tables:
                    quoted_table = preparer.quote(old_table)
                    connection.exec_driver_sql(
                        f"DROP TABLE IF EXISTS {quoted_table}"
                    )

        # Start table naming from an empty schema for this upload batch.
        existing_tables = []

        # Add each selected dataset as a separate table in the fresh database.
        uploaded_datasets = []

        for dataset in prepared_datasets:
            table_name = generate_table_name(
                dataset["filename"],
                existing_tables,
            )

            database_path, engine = add_dataset_table(
                dataset["dataframe"],
                table_name,
            )

            created_tables.append(table_name)
            existing_tables.append(table_name)

            information = dataset["information"]
            uploaded_datasets.append({
                "filename": dataset["filename"],
                "table_name": table_name,
                "rows": information["rows"],
                "columns": information["columns"],
                "column_names": information["column_names"],
                "data_types": information["data_types"],
                "missing_values": information["missing_values"],
            })

        current_database_path = database_path
        current_schema = extract_schema(str(current_database_path))
        _refresh_schema_profile()

        schema_manager = SchemaManager(current_schema)
        conversation_manager.clear_history()

        return {
            "success": True,
            "message": "Multiple datasets uploaded successfully.",
            "uploaded_datasets": uploaded_datasets,
            "database": {"path": str(current_database_path)},
            "tables": schema_manager.get_tables(),
            "schema": current_schema,
        }

    except ValueError as error:
        # Remove tables created by this request if a later import fails.
        if created_tables:
            try:
                engine = get_database_engine()
                with engine.begin() as connection:
                    for table_name in reversed(created_tables):
                        safe_name = table_name.replace('"', '""')
                        connection.exec_driver_sql(
                            f'DROP TABLE IF EXISTS "{safe_name}"'
                        )
            except Exception:
                pass

        raise HTTPException(status_code=400, detail=str(error))

    except Exception as error:
        if created_tables:
            try:
                engine = get_database_engine()
                with engine.begin() as connection:
                    for table_name in reversed(created_tables):
                        safe_name = table_name.replace('"', '""')
                        connection.exec_driver_sql(
                            f'DROP TABLE IF EXISTS "{safe_name}"'
                        )
            except Exception:
                pass

        raise HTTPException(
            status_code=500,
            detail=f"Multiple dataset processing failed: {error}",
        )

    finally:
        for upload_file in files:
            try:
                await upload_file.close()
            except Exception:
                pass


# ================================================================
# GET CURRENT SCHEMA
# ================================================================

@app.get("/schema")
def get_schema():
    if current_schema is None:
        raise HTTPException(
            status_code=404,
            detail="No dataset has been uploaded yet.",
        )

    schema_manager = SchemaManager(current_schema)

    return {
        "success": True,
        "schema": current_schema,
        "tables": schema_manager.get_tables(),
        "formatted_schema": schema_manager.format_for_llm(),
    }
# ================================================================
# NATURAL LANGUAGE QUERY
# ================================================================

@app.post("/query")
def execute_natural_language_query(request: QueryRequest):
    global current_database_path
    global current_schema

    user_question = request.get_question()

    if current_database_path is None:
        raise HTTPException(
            status_code=400,
            detail="Please upload a dataset before asking a question.",
        )

    if current_schema is None:
        raise HTTPException(
            status_code=400,
            detail="Database schema is not available.",
        )

    if not user_question:
        raise HTTPException(
            status_code=400,
            detail="Question cannot be empty.",
        )

    try:
        # --------------------------------------------------------
        # 1. Schema manager
        # --------------------------------------------------------

        schema_manager = SchemaManager(current_schema)
        formatted_schema = schema_manager.format_for_llm()

        # --------------------------------------------------------
        # 2. Language processing
        # --------------------------------------------------------

        query_processor = QueryProcessor(
            user_question,
            current_schema,
        )

        processed_result = query_processor.process()

        processed_query = processed_result.get(
            "processed_query",
            user_question,
        )

        semantic_hints = processed_result.get(
            "semantic_hints",
            [],
        )

        # --------------------------------------------------------
        # 3. Conversation manager
        # --------------------------------------------------------

        conversation_context = conversation_manager.get_context_info(
            processed_query
        )

        is_follow_up = conversation_context.get(
            "is_follow_up",
            False,
        )

        relevant_context = conversation_context.get(
            "relevant_context",
            [],
        )

        # --------------------------------------------------------
        # 4. Resolve conversational context
        # --------------------------------------------------------

        context_resolver = ContextResolver(
            current_question=processed_query,
            previous_context=relevant_context,
            schema=current_schema,
            semantic_hints=semantic_hints,
        )

        resolved_context = context_resolver.resolve()

        resolved_query = resolved_context.get(
            "resolved_query",
            processed_query,
        )

        # --------------------------------------------------------
        # PHASE 2: QUESTION ANALYSIS AND STRUCTURED QUERY PLAN
        # Analyze the language-normalized, context-resolved question.
        # --------------------------------------------------------

        question_analysis = QuestionAnalyzer(current_schema).analyze(resolved_query)
        query_plan = QueryPlanner(current_schema).build_plan(question_analysis)
        query_plan["schema_profile_available"] = bool(current_schema_profile)

        # --------------------------------------------------------
        # 5. Build the prompt
        # --------------------------------------------------------

        prompt_builder = PromptBuilder(
            schema=formatted_schema,
            conversation_history=relevant_context,
            current_question=resolved_query,
            semantic_hints=semantic_hints,
            resolved_context=resolved_context,
        )

        prompt = prompt_builder.build_prompt()
        prompt += (
            "\n\nSTRUCTURED QUERY PLAN (ADVISORY; preserve the resolved "
            "question and conversation context):\n"
            + __import__("json").dumps(query_plan, ensure_ascii=False, default=str)
        )
        if current_schema_profile:
            prompt += (
                "\n\nDYNAMIC SCHEMA PROFILE (physical identifiers remain "
                "authoritative):\n"
                + __import__("json").dumps(current_schema_profile, ensure_ascii=False, default=str)
            )

        # --------------------------------------------------------
        # 6. Generate initial SQL
        # --------------------------------------------------------

        generated_sql = SQLGenerator(qwen_client, max_new_tokens=256).generate_from_prompt(prompt)

        generated_sql = _normalize_generated_sql(
            sql=generated_sql,
            schema=current_schema,
            semantic_hints=semantic_hints,
        )

        original_generated_sql = generated_sql

        requested_projection = _get_requested_projection(
            processed_query,
            current_schema,
        )

        retry_used = False
        deterministic_repair_used = False
        resolved_conditions_applied = False
        correction_reason = []

        # --------------------------------------------------------
        # Shared validation routine
        # --------------------------------------------------------

        def validate_sql(sql):
            validator = SQLValidator(sql, current_schema)

            return {
                "syntax": validator.validate(),
                "schema": validator.validate_schema(),
                "semantic": validator.validate_semantic_constraints(
                    semantic_hints
                ),
                "read_only": validator.is_read_only(),
                "projection": _validate_requested_projection(
                    sql,
                    requested_projection,
                ),
                "aggregation": _validate_aggregation_intent(
                    sql,
                    processed_query,
                    current_schema,
                ),
            }

        def validations_pass(validation):
            return (
                validation["syntax"].get("valid", False)
                and validation["schema"].get("valid", False)
                and validation["semantic"].get("valid", False)
                and validation["read_only"]
                and validation["projection"].get("valid", False)
                and validation.get(
                    "aggregation",
                    {"valid": True},
                ).get("valid", False)
            )

        validations = validate_sql(generated_sql)

        # --------------------------------------------------------
        # 7. One Qwen correction attempt
        # --------------------------------------------------------

        if not validations_pass(validations):
            retry_used = True

            for key in (
                "syntax",
                "schema",
                "semantic",
                "projection",
            ):
                error = validations[key].get("error")

                if error:
                    correction_reason.append(error)

            correction_reason.extend(
                validations["semantic"].get(
                    "violations",
                    [],
                )
            )

            if not validations["read_only"]:
                correction_reason.append(
                    "Generated SQL must be read-only."
                )

            correction_reason = list(
                dict.fromkeys(correction_reason)
            )

            correction_prompt = (
                prompt_builder.build_correction_prompt(
                    original_prompt=prompt,
                    generated_sql=generated_sql,
                    validation_errors=correction_reason,
                )
            )

            generated_sql = qwen_client.generate_sql(
                correction_prompt
            )

            generated_sql = _normalize_generated_sql(
                sql=generated_sql,
                schema=current_schema,
                semantic_hints=semantic_hints,
            )

            validations = validate_sql(generated_sql)

        # --------------------------------------------------------
        # 8. Projection fallback
        # --------------------------------------------------------

        if (
            not validations_pass(validations)
            and not validations["projection"].get("valid", False)
            and requested_projection
        ):
            fallback_sql = _build_projection_fallback(
                generated_sql=generated_sql,
                requested_columns=requested_projection,
                schema=current_schema,
            )

            if fallback_sql:
                fallback_sql = _normalize_generated_sql(
                    sql=fallback_sql,
                    schema=current_schema,
                    semantic_hints=semantic_hints,
                )

                fallback_validations = validate_sql(fallback_sql)

                if validations_pass(fallback_validations):
                    generated_sql = fallback_sql
                    validations = fallback_validations

                    correction_reason.append(
                        "Schema-driven projection fallback applied."
                    )

        # --------------------------------------------------------
        # 9. Deterministic SQL repair
        # --------------------------------------------------------

        if (
            not validations_pass(validations)
            and requested_projection
        ):
            repaired_sql = _build_deterministic_sql_repair(
                generated_sql=generated_sql,
                requested_columns=requested_projection,
                schema=current_schema,
                resolved_context=resolved_context,
            )

            if repaired_sql:
                repaired_sql = _normalize_generated_sql(
                    sql=repaired_sql,
                    schema=current_schema,
                    semantic_hints=semantic_hints,
                )

                repaired_validations = validate_sql(repaired_sql)

                if validations_pass(repaired_validations):
                    generated_sql = repaired_sql
                    validations = repaired_validations

                    deterministic_repair_used = True

                    correction_reason.append(
                        "Deterministic SQL repair passed validation."
                    )

        # --------------------------------------------------------
        # PHASE 3: BOUNDED MODULE-LEVEL SQL CORRECTION
        # --------------------------------------------------------

        phase3_correction = None
        if not validations_pass(validations):
            corrector = SQLCorrector(
                qwen_client,
                max_attempts=1,
                validator_factory=lambda sql, schema: SQLValidator(sql, schema),
            )
            phase3_correction = corrector.correct(
                question=resolved_query,
                plan=query_plan,
                schema=current_schema,
                sql=generated_sql,
            )
            if phase3_correction.get("valid"):
                candidate_sql = phase3_correction.get("sql")
                candidate_validations = validate_sql(candidate_sql)
                if validations_pass(candidate_validations):
                    generated_sql = candidate_sql
                    validations = candidate_validations
                    correction_reason.append("Phase 3 bounded SQL correction passed application validation.")

        # --------------------------------------------------------
        # 10. Enforce authoritative resolved conditions
        # --------------------------------------------------------

        # ContextResolver provides the final filter state for a
        # conversational follow-up. Apply it before execution so
        # replaced conditions do not remain in the generated SQL.

        if (
            resolved_context.get("is_follow_up", False)
            and isinstance(
                resolved_context.get("merged_conditions"),
                list,
            )
        ):
            enforced_sql = _enforce_resolved_conditions(
                generated_sql=generated_sql,
                schema=current_schema,
                resolved_context=resolved_context,
            )

            if enforced_sql is not None:
                enforced_sql = _normalize_generated_sql(
                    sql=enforced_sql,
                    schema=current_schema,
                    semantic_hints=semantic_hints,
                )

                enforced_validations = validate_sql(enforced_sql)

                if validations_pass(enforced_validations):
                    if enforced_sql != generated_sql:
                        correction_reason.append(
                            "Authoritative resolved conditions applied."
                        )

                    generated_sql = enforced_sql
                    validations = enforced_validations
                    resolved_conditions_applied = True

                else:
                    correction_reason.append(
                        "Resolved-condition enforcement was not applied "
                        "because the resulting SQL failed validation."
                    )

        # --------------------------------------------------------
        # 11. Final validation gate (application checks + Phase 3 gate)
        # --------------------------------------------------------

        phase3_gate_result = SQLValidationGate(
            current_schema,
            validator_factory=lambda sql, schema: SQLValidator(sql, schema),
        ).validate(generated_sql) if validations_pass(validations) else {
            "valid": False, "stage": "application_validation", "error": "Application validation failed."
        }
        validations["phase3_gate"] = phase3_gate_result

        if not validations_pass(validations) or not phase3_gate_result.get("valid"):
            return {
                "success": False,
                "message": (
                    "Generated SQL could not pass validation. "
                    "The query was not executed."
                ),
                "original_question": user_question,
                "processed_query": processed_query,
                "resolved_query": resolved_query,
                "resolved_context": resolved_context,
                "semantic_hints": semantic_hints,
                "query_plan": query_plan,
                "phase3_correction": phase3_correction,
                "requested_projection": requested_projection,
                "original_generated_sql": original_generated_sql,
                "generated_sql": generated_sql,
                "retry_used": retry_used,
                "deterministic_repair_used": deterministic_repair_used,
                "resolved_conditions_applied": resolved_conditions_applied,
                "correction_reason": correction_reason,
                "validations": validations,
                "conversation_context": {
                    "is_follow_up": is_follow_up,
                    "relevant_context": relevant_context,
                },
                "conversation_history": conversation_manager.get_history(),
            }

        # --------------------------------------------------------
        # 12. Execute validated SQL
        # --------------------------------------------------------

        # PHASE 4: Execute through the SQLite read-only authorizer and row limit.
        query_executor = SafeQueryExecutor(str(current_database_path))
        execution_result = query_executor.execute(generated_sql)

        verification_plan = dict(query_plan)
        if requested_projection:
            verification_plan["requested_columns"] = requested_projection
        result_verification = ResultVerifier().verify(
            execution_result,
            plan=verification_plan,
        )
        generated_answer = AnswerGenerator().generate(
            question=user_question,
            execution_result=execution_result,
            verification=result_verification,
            language="te" if any("\u0c00" <= ch <= "\u0c7f" for ch in user_question) else "en",
        )

        # --------------------------------------------------------
        # 13. Process results
        # --------------------------------------------------------

        result_processor = ResultProcessor(
            execution_result,
            generated_sql,
        )

        processed_result_data = result_processor.process()

        # --------------------------------------------------------
        # 14. Explain SQL
        # --------------------------------------------------------

        sql_explainer = SQLExplainer(generated_sql)
        explanation = sql_explainer.explain()

        # --------------------------------------------------------
        # 15. Visualization
        # --------------------------------------------------------

        visualization_engine = VisualizationEngine(
            processed_result_data
        )

        visualization = visualization_engine.generate()

        # --------------------------------------------------------
        # 16. Conversation history
        # --------------------------------------------------------

        result_summary = {
            "result_type": processed_result_data.get(
                "result_type"
            ),
            "row_count": processed_result_data.get(
                "row_count",
                0,
            ),
        }

        conversation_manager.add_query(
            original_query=user_question,
            processed_query=processed_query,
            generated_sql=generated_sql,
            result_summary=result_summary,
        )

        # --------------------------------------------------------
        # 17. Successful response
        # --------------------------------------------------------

        return {
            "success": True,
            "original_question": user_question,
            "processed_query": processed_query,
            "resolved_query": resolved_query,
            "query_plan": query_plan,
            "phase3_correction": phase3_correction,
            "result_verification": result_verification,
            "generated_answer": generated_answer,
            "resolved_context": resolved_context,
            "semantic_hints": semantic_hints,
            "is_follow_up": is_follow_up,
            "retry_used": retry_used,
            "deterministic_repair_used": deterministic_repair_used,
            "resolved_conditions_applied": resolved_conditions_applied,
            "correction_reason": correction_reason,
            "requested_projection": requested_projection,
            "original_generated_sql": original_generated_sql,
            "generated_sql": generated_sql,
            "validations": validations,
            "execution": execution_result,
            "result": processed_result_data,
            "explanation": explanation,
            "visualization": visualization,
            "conversation_context": {
                "is_follow_up": is_follow_up,
                "relevant_context": relevant_context,
            },
            "conversation_history": conversation_manager.get_history(),
        }

    except HTTPException:
        raise

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=str(error),
        )

# ================================================================
# CUSTOM OPENAPI SCHEMA FOR SWAGGER FILE UPLOADS
# ================================================================

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema

    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
        openapi_version="3.0.3",
    )

    def convert_file_schema(node):
        if isinstance(node, dict):
            if node.get("contentMediaType") == "application/octet-stream":
                node.pop("contentMediaType", None)
                node["format"] = "binary"

            for value in node.values():
                convert_file_schema(value)

        elif isinstance(node, list):
            for item in node:
                convert_file_schema(item)

    convert_file_schema(openapi_schema)
    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi

