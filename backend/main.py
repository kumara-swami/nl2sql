from contextlib import asynccontextmanager, contextmanager
import logging
from pathlib import Path
import re
from uuid import uuid4

import sqlglot
from sqlglot import exp
from sqlalchemy import inspect

from fastapi import Depends, FastAPI, File, Form, Query, Request, Response, UploadFile, HTTPException
from fastapi.openapi.utils import get_openapi
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from config import get_settings
from security.auth_service import (
    AuthConflictError,
    AuthError,
    AuthNotFoundError,
    AuthService,
    AuthValidationError,
    AuthenticatedUser,
    AuthorizationError,
)
from security.middleware import (
    RequestContextMiddleware,
    SlidingWindowRateLimiter,
    configure_logging,
    get_client_ip,
    request_id_var,
    user_id_var,
)

from dataset.config import get_dataset_config
from dataset.uploader import cleanup_uploaded_file, save_uploaded_file
from dataset.processor import process_dataset
from dataset.validator import DatasetValidationError

from database import database_manager
from database.database_manager import (
    create_database,
    get_database_engine,
    database_engine_scope,
    generate_table_name,
    add_dataset_table,
    dispose_engine,
    drop_table_if_exists,
)
from database.schema_extractor import extract_schema
from storage.registry import (
    ConversationConflictError,
    ConversationNotFoundError,
    CrossWorkspaceAccessError,
    DatasetNotFoundError,
    DatasetRegistry,
    RelationshipNotFoundError,
    StaleRelationshipError,
    WorkspaceNotFoundError,
    WorkspaceRecoveryError,
)
from storage.schema_recovery import recover_workspace_state

from schema.schema_manager import SchemaManager

from intelligence.schema_analyzer import SchemaAnalyzer
from intelligence.question_analyzer import QuestionAnalyzer
from intelligence.query_ir import QueryIR
from intelligence.query_planner import QueryPlanner
from intelligence.semantic_linker import tokenize_identifier

from language.query_processor import QueryProcessor

from conversation.conversation_manager import ConversationManager
from conversation.context_resolver import ContextResolver
from conversation.dialogue_state import (
    DialogueStateManager,
    PendingClarification,
)
from conversation.ir_updater import (
    ConversationalIRUpdater,
    FollowUpClassifier,
    apply_ir_clauses_to_sql_ast,
)

from llm.prompt_builder import PromptBuilder, PromptBudgetExceededError
from llm.qwen_client import (
    QwenClient,
    OllamaConnectionError,
    OllamaModelNotFoundError,
    OllamaTimeoutError,
    OllamaInferenceError,
)

from sql.execution_config import get_execution_config
from sql.sql_generator import SQLGenerator
from sql.sql_validation_gate import SQLValidationGate
from sql.sql_corrector import SQLCorrector

from database.query_executor import QueryExecutor, get_execution_semaphore

from verification.result_verifier import ResultVerifier
from verification.answer_generator import AnswerGenerator

from result.result_processor import ResultProcessor

from explanation.sql_explainer import SQLExplainer
from language.localization import (
    localize_clarification,
    localize_error,
    resolve_response_language,
)

from visualization.visualization_engine import VisualizationEngine


# ================================================================
# CONFIGURATION, LOGGING & FASTAPI APPLICATION
# ================================================================

settings = get_settings(strict=True)
configure_logging(settings)
logger = logging.getLogger("nl_to_sql")
rate_limiter = SlidingWindowRateLimiter()


def _sanitize_public_error(message: str | None, fallback: str = "An error occurred.") -> str:
    """Strip Windows/POSIX filesystem paths before returning error details to clients."""
    text = str(message or "").strip()
    if not text:
        return fallback
    text = re.sub(r"[A-Za-z]:\\[^\s'\";]+", "<redacted_path>", text)
    text = re.sub(r"/(?:tmp|var|home|Users|app|etc)/[^\s'\";]+", "<redacted_path>", text)
    return text


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    logger.info(
        "application_startup",
        extra={
            "event": "application_startup",
            "app_env": settings.app_env,
            "auth_enabled": settings.auth_enabled,
            "ollama_model": settings.ollama_model,
        },
    )
    dataset_registry.ensure_default_workspace()
    auth_service.initialize()
    try:
        bootstrapped = auth_service.bootstrap_admin_if_configured()
        if bootstrapped:
            logger.info(
                "admin_bootstrap_created",
                extra={"event": "admin_bootstrap_created", "user_id": bootstrapped["user_id"]},
            )
    except Exception as exc:
        logger.warning("Admin bootstrap skipped: %s", _sanitize_public_error(str(exc)))
    try:
        recovered = recover_workspace_state(
            dataset_registry,
            DatasetRegistry.DEFAULT_WORKSPACE_ID,
        )
        _sync_active_cache(DatasetRegistry.DEFAULT_WORKSPACE_ID, recovered)
    except Exception as exc:
        logger.warning("Startup recovery deferred: %s", _sanitize_public_error(str(exc)))
    yield
    pending_relationship_confirmations.clear()
    logger.info("application_shutdown", extra={"event": "application_shutdown"})


app = FastAPI(
    title="Natural Language to SQL System",
    description=(
        "Multilingual and conversational Natural Language "
        "to SQL system using Qwen 2.5."
    ),
    version="1.0.0",
    lifespan=_lifespan,
    docs_url="/docs" if settings.expose_docs else None,
    redoc_url="/redoc" if settings.expose_docs else None,
    openapi_url="/openapi.json" if settings.expose_docs else None,
)


@app.exception_handler(HTTPException)
async def _sanitized_http_exception_handler(_request: Request, exc: HTTPException):
    detail = exc.detail
    if isinstance(detail, str):
        detail = _sanitize_public_error(detail)
    headers = dict(exc.headers or {})
    headers["X-Request-ID"] = request_id_var.get()
    return JSONResponse(
        status_code=exc.status_code,
        headers=headers,
        content={
            "success": False,
            "detail": detail,
            "request_id": request_id_var.get(),
        },
    )


# ================================================================
# SECURITY, OBSERVABILITY & STRICT CORS MIDDLEWARE
# ================================================================

app.add_middleware(
    RequestContextMiddleware,
    settings=settings,
    rate_limiter=rate_limiter,
    logger=logger,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_allowed_origins),
    allow_credentials=settings.cors_allow_credentials,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["X-Request-ID", "Retry-After"],
)


# ================================================================
# GLOBAL COMPONENTS
# ================================================================

conversation_manager = ConversationManager()
conversation_managers: dict[str, ConversationManager] = {
    DatasetRegistry.DEFAULT_WORKSPACE_ID: conversation_manager,
}
qwen_client = QwenClient(
    model_name=settings.ollama_model,
    base_url=settings.ollama_base_url,
    timeout=settings.ollama_timeout_s,
    num_ctx=settings.ollama_num_ctx,
    keep_alive=settings.ollama_keep_alive,
)
dataset_registry = DatasetRegistry()
auth_service = AuthService(lambda: dataset_registry.registry_path, settings)
active_workspace_id = DatasetRegistry.DEFAULT_WORKSPACE_ID

current_database_path = None
current_schema = None
current_schema_profile = None

# Relationship confirmations are scoped to the currently loaded workspace database.
# They are kept in memory for this running backend process.
pending_relationship_confirmations: dict[str, dict] = {}
confirmed_relationships: dict[str, list[dict]] = {}


def _get_conversation_manager(workspace_id: str) -> ConversationManager:
    if workspace_id == DatasetRegistry.DEFAULT_WORKSPACE_ID:
        return conversation_manager
    if workspace_id not in conversation_managers:
        conversation_managers[workspace_id] = ConversationManager()
    return conversation_managers[workspace_id]


def _database_key(workspace_id: str | None = None, db_path: str | Path | None = None) -> str:
    ws = workspace_id or active_workspace_id or DatasetRegistry.DEFAULT_WORKSPACE_ID
    path_str = str(db_path) if db_path is not None else (
        str(current_database_path) if current_database_path is not None else ""
    )
    return f"{ws}:{path_str}"


def _normalize_relationship_identifier(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value).strip().casefold())


def _is_explicit_relationship_confirmation(message: str, relationship: dict) -> bool:
    """
    Accept an affirmative conversational response that references either the
    relationship_id or the participating schema identifiers/columns dynamically.
    No domain-specific words or column names are hardcoded.
    """
    text = str(message or "").casefold()
    affirmative = bool(
        re.search(
            r"\b(yes|yeah|yep|correct|confirmed|confirm|approve|approved|accept|that's right|that is right)\b",
            text,
        )
    )
    if not affirmative:
        return False

    rel_id = str(relationship.get("relationship_id") or "").casefold()
    if rel_id and rel_id in text:
        return True

    msg_tokens = set(tokenize_identifier(text))
    rel_tokens: set[str] = set()
    for key in ("left_column", "right_column", "source_column", "target_column"):
        val = str(relationship.get(key) or "")
        rel_tokens.update(tokenize_identifier(val))

    mentions_target_column = bool(rel_tokens and rel_tokens.intersection(msg_tokens))
    relational_cue = any(
        term in text
        for term in (
            "same",
            "refer",
            "refers",
            "both",
            "join",
            "match",
            "connect",
            "link",
            "equal",
            "entity",
            "key",
            "column",
            "relationship",
        )
    )
    return mentions_target_column and relational_cue


def _relationship_confirmation_prompt(relationship: dict) -> str:
    rel_id = relationship.get("relationship_id", "")
    left_table = relationship.get("left_table", "the first table")
    left_column = relationship.get("left_column", "the matching column")
    right_table = relationship.get("right_table", "the second table")
    right_column = relationship.get("right_column", "the matching column")
    score = relationship.get("confidence_score")
    score_note = f" (confidence={score:.2f})" if isinstance(score, (int, float)) else ""
    id_note = f" [{rel_id}]" if rel_id else ""
    return (
        f"Do {left_table}.{left_column} and {right_table}.{right_column}{score_note}{id_note} "
        "refer to the same entity/key? Confirm this relationship to allow joining on "
        f"{left_column} = {right_column}."
    )


def _apply_confirmed_relationship(query_plan: dict, relationship: dict) -> bool:
    """Promote only the exact user-confirmed table/column pair in the current plan."""
    join = query_plan.get("join") or {}
    candidates = join.get("relationship_candidates") or []
    target = (
        str(relationship.get("left_table", "")),
        _normalize_relationship_identifier(relationship.get("left_column", "")),
        str(relationship.get("right_table", "")),
        _normalize_relationship_identifier(relationship.get("right_column", "")),
    )

    matched = None
    for candidate in candidates:
        candidate_key = (
            str(candidate.get("left_table", "")),
            _normalize_relationship_identifier(candidate.get("left_column", "")),
            str(candidate.get("right_table", "")),
            _normalize_relationship_identifier(candidate.get("right_column", "")),
        )
        reverse_key = (candidate_key[2], candidate_key[3], candidate_key[0], candidate_key[1])
        if candidate_key == target or reverse_key == target:
            matched = candidate
            break

    if matched is None:
        return False

    matched["verified"] = True
    matched["status"] = "confirmed"
    matched["relationship_type"] = "user_confirmed"
    matched["verification_source"] = "explicit_user_confirmation"
    matched["verified_by_user"] = True
    matched["note"] = (
        "The user explicitly confirmed this relationship. "
        "It is eligible for JOIN planning but is not a database-declared foreign key."
    )

    verified_list = [
        item for item in candidates if item.get("verified") is True
    ]
    join["verified_relationships"] = verified_list
    join["approved_path"] = verified_list
    join["join_predicates"] = QueryPlanner._format_predicates(verified_list)
    join["status"] = "approved"
    join["pending_suggestions"] = []
    join["must_not_invent_key"] = True
    query_plan["join"] = join

    if len(verified_list) >= 1:
        query_plan["needs_clarification"] = False
        query_plan["clarification_type"] = None
        warnings = query_plan.get("warnings") or []
        query_plan["warnings"] = [
            warning for warning in warnings
            if "inferred rather than verified" not in warning.casefold()
            and "inferred, unverified" not in warning.casefold()
            and "explicit user confirmation" not in warning.casefold()
        ]
        query_plan["sql_generation_instruction"] = (
            "Generate read-only SQL using verified schema identifiers and the "
            "explicitly user-confirmed relationship in join.approved_path / "
            "join.verified_relationships. Preserve exact physical identifiers."
        )
        return True

    query_plan["needs_clarification"] = True
    return False


def _build_schema_profile(database_path: str | Path, schema: dict) -> dict:
    analyzer = SchemaAnalyzer(str(database_path))
    try:
        return analyzer.analyze(existing_schema=schema)
    finally:
        analyzer.close()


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
# SEMANTIC-HINT-BASED SINGLE-TABLE REPAIR
# ================================================================

def _repair_single_table_from_semantic_hints(
    sql: str,
    schema: dict,
    semantic_hints: list,
) -> str | None:
    """Repair a wrong table choice only when one schema-backed hint
    identifies the correct table and column unambiguously.

    This deliberately handles only a simple, single-table SELECT. JOINs,
    CTEs, subqueries, unions, and ambiguous hints are left untouched.
    """
    if not sql or not isinstance(schema, dict) or not isinstance(semantic_hints, list):
        return None

    usable_hints = [
        hint for hint in semantic_hints
        if isinstance(hint, dict)
        and isinstance(hint.get("table"), str)
        and isinstance(hint.get("column"), str)
        and hint.get("table") in schema
    ]

    # Do not guess if more than one distinct table/column is indicated.
    unique_hints = {
        (hint["table"], hint["column"])
        for hint in usable_hints
    }
    if len(unique_hints) != 1:
        return None

    target_table, target_column = next(iter(unique_hints))

    def actual_columns(table_info: dict) -> list[str]:
        columns = table_info.get("columns", [])
        if isinstance(columns, dict):
            result = []
            for key, value in columns.items():
                if isinstance(key, str):
                    result.append(key)
                if isinstance(value, dict) and isinstance(value.get("name"), str):
                    result.append(value["name"])
            return list(dict.fromkeys(result))
        if isinstance(columns, list):
            result = []
            for item in columns:
                if isinstance(item, str):
                    result.append(item)
                elif isinstance(item, dict):
                    name = item.get("name") or item.get("column_name")
                    if isinstance(name, str):
                        result.append(name)
            return result
        return []

    def has_column(table_name: str, column_name: str) -> bool:
        info = schema.get(table_name)
        if not isinstance(info, dict):
            return False
        wanted = _normalize_column_term(column_name)
        return any(
            _normalize_column_term(name) == wanted
            for name in actual_columns(info)
        )

    if not has_column(target_table, target_column):
        return None

    try:
        parsed = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return None

    if not isinstance(parsed, exp.Select):
        return None
    if (
        parsed.args.get("with_") is not None
        or parsed.args.get("joins")
        or parsed.find(exp.Join) is not None
        or parsed.find(exp.CTE) is not None
        or parsed.find(exp.Subquery) is not None
        or parsed.find(exp.Union) is not None
    ):
        return None

    tables = [table for table in parsed.find_all(exp.Table)]
    if len(tables) != 1:
        return None

    selected_table = tables[0]
    selected_name = selected_table.name
    if selected_name == target_table:
        return None

    # If the selected table also contains this column, table replacement
    # is not justified by this hint alone.
    if has_column(selected_name, target_column):
        return None

    if not isinstance(schema.get(selected_name), dict):
        return None

    # Replace only the physical table identifier and preserve any alias.
    existing_alias = selected_table.alias
    selected_table.set(
        "this",
        exp.Identifier(this=target_table, quoted=True),
    )

    qualifier = existing_alias if existing_alias else target_table

    # Qualify matching unqualified references so validation resolves them
    # against the selected table, without changing unrelated identifiers.
    target_normalized = _normalize_column_term(target_column)
    for column in parsed.find_all(exp.Column):
        if (
            column.name
            and not column.table
            and _normalize_column_term(column.name) == target_normalized
        ):
            column.set(
                "table",
                exp.Identifier(this=qualifier, quoted=True),
            )

    return parsed.sql(dialect="sqlite")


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


def _get_schema_column_metadata(schema: dict) -> list[dict]:
    """Extract schema columns with declared type classification."""
    if not isinstance(schema, dict):
        return []

    numeric_tokens = (
        "INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT",
        "REAL", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "NUMBER",
    )
    temporal_tokens = ("DATE", "TIME", "TIMESTAMP")
    text_tokens = ("TEXT", "CHAR", "VARCHAR", "CLOB", "STR")

    tables_container = schema.get("tables")
    if isinstance(tables_container, dict):
        table_entries = tables_container.values()
    elif isinstance(tables_container, list):
        table_entries = tables_container
    else:
        table_entries = [
            info for key, info in schema.items()
            if not str(key).startswith("_") and isinstance(info, dict)
        ]

    seen: dict[str, dict] = {}
    for table_info in table_entries:
        if not isinstance(table_info, dict):
            continue
        table_columns = table_info.get("columns", [])
        items = []
        if isinstance(table_columns, dict):
            for col_name, col_info in table_columns.items():
                ctype = col_info.get("type", "") if isinstance(col_info, dict) else ""
                items.append((col_name, ctype))
        elif isinstance(table_columns, list):
            for col in table_columns:
                if isinstance(col, str):
                    items.append((col, ""))
                elif isinstance(col, dict):
                    name = col.get("name") or col.get("column_name")
                    ctype = col.get("type") or col.get("data_type") or ""
                    if isinstance(name, str) and name.strip():
                        items.append((name, str(ctype)))

        for name, ctype in items:
            if not isinstance(name, str) or not name.strip() or name in seen:
                continue
            upper_t = str(ctype or "").upper()
            is_numeric = any(tok in upper_t for tok in numeric_tokens)
            is_temporal = any(tok in upper_t for tok in temporal_tokens)
            is_text = any(tok in upper_t for tok in text_tokens) and not is_numeric and not is_temporal
            seen[name] = {
                "name": name,
                "type": str(ctype or ""),
                "is_numeric": is_numeric,
                "is_temporal": is_temporal,
                "is_text": is_text,
            }

    return list(seen.values())


def _is_column_compatible_with_aggregation(col_meta: dict, operation: str, has_typed_schema: bool) -> bool:
    op = (operation or "").upper()
    if op in ("AVG", "SUM"):
        if not has_typed_schema:
            return not col_meta["is_text"]
        return col_meta["is_numeric"]
    if op in ("MIN", "MAX"):
        if not has_typed_schema:
            return True
        return col_meta["is_numeric"] or col_meta["is_temporal"]
    return True


def _resolve_aggregation_column_details(
    question: str,
    schema: dict,
    operation: str | None = None,
    generated_sql: str | None = None,
    query_plan: dict | None = None,
    semantic_hints: list | None = None,
) -> dict:
    """
    Resolve the aggregation target column using prioritized evidence:
      1. Explicit aggregation expression in generated SQL (when compatible)
      2. Explicit aggregation target in the natural-language question
      3. Structured query plan and semantic hints (excluding pure filter columns)
      4. Compatible schema data types
      5. Contextual proximity to aggregation cues
    Preserves ambiguity when multiple compatible targets remain tied or unspecified.
    """
    op = (operation or (_detect_aggregation_intent(question) or {}).get("operation") or "").upper()
    col_metadata = _get_schema_column_metadata(schema)
    if not col_metadata:
        return {"status": "none", "column": None, "candidates": []}

    has_typed_schema = any(m["is_numeric"] or m["is_temporal"] or m["is_text"] for m in col_metadata)
    compatible_meta = [
        m for m in col_metadata
        if _is_column_compatible_with_aggregation(m, op, has_typed_schema)
    ]
    compatible_by_norm = {
        _normalize_column_term(m["name"]): m for m in compatible_meta
    }
    all_by_norm = {
        _normalize_column_term(m["name"]): m for m in col_metadata
    }

    # Filter columns from semantic hints (e.g., department = 'CSE', age > 20).
    hint_filter_norms = {
        _normalize_column_term(h["column"])
        for h in (semantic_hints or [])
        if isinstance(h, dict) and isinstance(h.get("column"), str)
    }

    # 1. Inspect explicit aggregation expression in generated SQL if supplied.
    sql_agg_columns: list[str] = []
    if generated_sql:
        try:
            parsed_sql = sqlglot.parse_one(generated_sql, read="sqlite")
            agg_map = {
                "AVG": exp.Avg, "SUM": exp.Sum, "COUNT": exp.Count,
                "MAX": exp.Max, "MIN": exp.Min,
            }
            agg_cls = agg_map.get(op)
            if isinstance(parsed_sql, exp.Select) and agg_cls is not None:
                for sel_expr in parsed_sql.expressions:
                    for node in sel_expr.walk():
                        if isinstance(node, agg_cls):
                            for col in node.find_all(exp.Column):
                                if col.name:
                                    sql_agg_columns.append(col.name)
        except Exception:
            pass

    for sql_col in sql_agg_columns:
        sql_norm = _normalize_column_term(sql_col)
        meta = all_by_norm.get(sql_norm)
        if meta is None:
            return {"status": "invalid_sql_column", "column": None, "candidates": [sql_col]}
        if not _is_column_compatible_with_aggregation(meta, op, has_typed_schema):
            return {"status": "incompatible_sql_column", "column": None, "candidates": [meta["name"]]}

    # 2. Match explicit column mentions in the question, preferring compatible types.
    normalized_question = _normalize_column_term(question)
    pre_filter_text = _normalize_column_term(
        re.split(r"\b(?:where|whose|having|when|with)\b", question or "", maxsplit=1, flags=re.IGNORECASE)[0]
    )

    agg_cue_pattern = (
        r"(?:average|avg|mean|sum|summation|total|maximum|max|highest|largest|greatest|"
        r"minimum|min|lowest|smallest)"
    )

    scored_candidates: list[tuple[tuple[int, int, int, int], dict]] = []
    for meta in compatible_meta:
        norm_col = _normalize_column_term(meta["name"])
        if not norm_col:
            continue

        col_pattern = r"(?<![a-z0-9])" + re.escape(norm_col) + r"(?![a-z0-9])"
        if not re.search(col_pattern, normalized_question):
            continue

        # Score:
        #   - direct proximity to aggregation keyword (e.g. "average marks", "total of quantity")
        #   - appears before filter clauses (WHERE/WHOSE/HAVING/WITH)
        #   - not exclusively a semantic filter hint column
        #   - specificity (word/char length) for overlapping names
        direct_agg_match = bool(
            re.search(
                rf"\b{agg_cue_pattern}\b(?:\s+(?:of|the|for|value|values))*\s+"
                rf"(?:[a-z0-9_]+\s*(?:,|and|or)\s*)*{col_pattern}",
                normalized_question,
            )
            or re.search(
                rf"{col_pattern}\s+(?:of\s+)?\b{agg_cue_pattern}\b",
                normalized_question,
            )
        )
        in_pre_filter = bool(re.search(col_pattern, pre_filter_text))
        not_filter_hint = norm_col not in hint_filter_norms
        score = (
            1 if direct_agg_match else 0,
            1 if in_pre_filter else 0,
            1 if not_filter_hint else 0,
            len(norm_col),
        )
        scored_candidates.append((score, meta))

    if scored_candidates:
        # Remove shorter substring matches when a longer column name contains them
        # at the same phrase position (e.g., "total_marks" vs "marks" if both exist).
        best_score = max(item[0][:3] for item in scored_candidates)
        top_tier = [item for item in scored_candidates if item[0][:3] == best_score]

        if len(top_tier) == 1:
            return {
                "status": "resolved",
                "column": top_tier[0][1]["name"],
                "candidates": [top_tier[0][1]["name"]],
            }

        # Multiple compatible columns tied in the same aggregation role:
        # check if one is an exact substring-superset of the other (not ambiguous).
        top_names = [item[1]["name"] for item in top_tier]
        max_len = max(len(_normalize_column_term(n)) for n in top_names)
        longest_names = [n for n in top_names if len(_normalize_column_term(n)) == max_len]
        if len(longest_names) == 1 and all(
            _normalize_column_term(other) in _normalize_column_term(longest_names[0])
            for other in top_names
        ):
            return {
                "status": "resolved",
                "column": longest_names[0],
                "candidates": longest_names,
            }

        return {"status": "ambiguous", "column": None, "candidates": top_names}

    # Check if user explicitly asked to aggregate an incompatible (e.g. TEXT) column.
    for meta in col_metadata:
        if meta in compatible_meta:
            continue
        norm_col = _normalize_column_term(meta["name"])
        if not norm_col:
            continue
        col_pattern = r"(?<![a-z0-9])" + re.escape(norm_col) + r"(?![a-z0-9])"
        if re.search(rf"\b{agg_cue_pattern}\b(?:\s+(?:of|the|for))*\s+{col_pattern}", normalized_question):
            return {"status": "incompatible_question_column", "column": None, "candidates": [meta["name"]]}

    # 3. No column explicitly mentioned in question: use SQL expression only when
    # schema has a single unambiguous compatible numeric column.
    if len(compatible_meta) == 1:
        only_col = compatible_meta[0]["name"]
        if not sql_agg_columns or any(
            _normalize_column_term(c) == _normalize_column_term(only_col)
            for c in sql_agg_columns
        ):
            return {"status": "resolved", "column": only_col, "candidates": [only_col]}

    if len(compatible_meta) > 1:
        return {
            "status": "ambiguous",
            "column": None,
            "candidates": [m["name"] for m in compatible_meta],
        }

    return {"status": "none", "column": None, "candidates": []}


def _resolve_aggregation_column(
    question: str,
    schema: dict,
    operation: str | None = None,
    generated_sql: str | None = None,
    query_plan: dict | None = None,
    semantic_hints: list | None = None,
) -> str | None:
    """
    Resolve the requested aggregation column from the current
    dataset schema. Never hardcode dataset-specific columns.
    """
    details = _resolve_aggregation_column_details(
        question=question,
        schema=schema,
        operation=operation,
        generated_sql=generated_sql,
        query_plan=query_plan,
        semantic_hints=semantic_hints,
    )
    return details.get("column")


def _validate_aggregation_intent(
    sql: str,
    question: str,
    schema: dict,
    query_plan: dict | None = None,
    semantic_hints: list | None = None,
) -> dict:
    """
    Verify that generated SQL performs the aggregation requested
    by the user and, when identifiable, uses a compatible requested column.
    """

    intent = _detect_aggregation_intent(question)

    # Top-N ranking, subquery comparison, or HAVING-only (no outer SELECT aggregate
    # requested) queries enforce aggregates via GROUP BY / HAVING / ORDER BY / CTEs.
    if isinstance(query_plan, dict) and (
        query_plan.get("operation") in {"ranking", "subquery"}
        or (
            bool((query_plan.get("aggregation") or {}).get("having"))
            and not (query_plan.get("aggregation") or {}).get("items")
        )
    ):
        return {
            "valid": True,
            "error": None,
        }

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

    details = _resolve_aggregation_column_details(
        question=question,
        schema=schema,
        operation=operation,
        generated_sql=sql,
        query_plan=query_plan,
        semantic_hints=semantic_hints,
    )

    status = details["status"]
    requested_column = details.get("column")

    if status in ("incompatible_sql_column", "incompatible_question_column"):
        bad_col = (details.get("candidates") or ["unknown"])[0]
        return {
            "valid": False,
            "error": (
                f"Column '{bad_col}' is not compatible with {operation} aggregation. "
                "Use an appropriate numeric or compatible schema column."
            ),
        }

    if status == "invalid_sql_column":
        bad_col = (details.get("candidates") or ["unknown"])[0]
        return {
            "valid": False,
            "error": (
                f"Aggregation column '{bad_col}' does not exist in the current schema."
            ),
        }

    if status == "ambiguous":
        cand_list = ", ".join(details.get("candidates") or [])
        return {
            "valid": False,
            "error": (
                f"Ambiguous {operation} aggregation target across multiple compatible columns "
                f"({cand_list}). Clarify which column should be aggregated, or return NEEDS_CLARIFICATION."
            ),
        }

    # If no specific column could be resolved safely, allow valid SQL aggregate.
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

    # Strip sorting and grouping clauses so ordering/grouping attributes
    # (e.g. "in descending order of marks", "sorted by age") are not
    # mistaken for the complete requested SELECT projection.
    sorting_and_grouping_patterns = (
        r"\b(?:in\s+)?(?:ascending|descending)\s+order\s+(?:of|by)\b.*$",
        r"\b(?:in\s+)?(?:ascending|descending)\s+order\b.*$",
        r"\b(?:sort|sorted|order|ordered|arrange|arranged)\s+by\b.*$",
        r"\b(?:group|grouped)\s+by\b.*$",
        r"\b(?:highest|largest|greatest|lowest|smallest)\s+first\b.*$",
        r"\bfrom\s+(?:highest|largest|lowest|smallest)\s+to\s+(?:lowest|smallest|highest|largest)\b.*$",
    )
    for pattern in sorting_and_grouping_patterns:
        projection_text = re.sub(
            pattern,
            "",
            projection_text,
            flags=re.IGNORECASE,
        ).strip()

    # Strip trailing filter phrases like "from the CSE department" or inline comparison
    # filters ("marks greater than 80", "in department CSE") so filter columns are not
    # mistaken for the complete requested SELECT projection.
    if not re.match(r"^\s*from\b", projection_text, flags=re.IGNORECASE):
        projection_text = re.split(
            r"\bfrom\b",
            projection_text,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()

    projection_text = re.sub(
        r"\b[A-Za-z_][A-Za-z0-9_]*\s+(?:is\s+)?(?:greater|more|less|fewer|above|below|over|under|equal)\s+(?:than|to)\s+(?:or\s+equal\s+to\s+)?-?\d+(?:\.\d+)?\b",
        " ",
        projection_text,
        flags=re.IGNORECASE,
    )
    projection_text = re.sub(
        r"\bin\s+(?:the\s+)?[A-Za-z_][A-Za-z0-9_]*\s+[A-Z0-9_'-]+\b",
        " ",
        projection_text,
    ).strip()

    normalized_projection = _normalize_column_term(
        projection_text
    )

    if re.search(
        r"\b(?:show|list|display|find|get|return)\s+all\b",
        normalized_projection,
    ):
        return []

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
# QUERY-IR-GROUNDED DETERMINISTIC BOOLEAN WHERE REPAIR
# ================================================================

def _repair_boolean_where_from_query_ir(
    generated_sql: str,
    query_plan: dict | None,
    schema: dict,
    resolved_context: dict | None = None,
) -> str | None:
    """
    Deterministically reconstruct SQLite WHERE Boolean grouping directly from
    QueryIR.conditions ONLY when:
      - generated_sql already contains every expected filter predicate leaf,
      - no extra unrequested WHERE filters or subqueries exist, and
      - validation failed solely due to operator precedence / AND-OR grouping.
    Never invents columns, operators, or literal values, and must always be
    revalidated through SQLValidationGate by the caller.
    """
    if not generated_sql or not isinstance(query_plan, dict):
        return None
    if isinstance(resolved_context, dict) and resolved_context.get("is_follow_up") and (
        resolved_context.get("merged_conditions")
        or resolved_context.get("preserved_conditions")
    ):
        return None

    ir = query_plan.get("query_ir")
    if not isinstance(ir, dict):
        return None
    cond_root = ir.get("conditions")
    if not isinstance(cond_root, dict) or "logical_operator" not in cond_root:
        return None

    try:
        parsed = sqlglot.parse_one(generated_sql, read="sqlite")
    except Exception:
        return None

    if not isinstance(parsed, exp.Select):
        return None
    if (
        parsed.args.get("with_") is not None
        or parsed.find(exp.Union) is not None
        or parsed.find(exp.Subquery) is not None
    ):
        return None

    where_node = parsed.args.get("where")
    if not isinstance(where_node, exp.Where) or where_node.this is None:
        return None
    where_expr = where_node.this

    # Do not rewrite implicit column-to-column join conditions inside WHERE.
    for eq in where_expr.find_all((exp.EQ, exp.NEQ)):
        if isinstance(eq.this, exp.Column) and isinstance(eq.expression, exp.Column):
            return None

    from sql.sql_consistency import SQLPlanConsistencyValidator
    consistency = SQLPlanConsistencyValidator(
        sql=generated_sql,
        query_plan=query_plan,
        schema=schema,
        resolved_context=resolved_context,
    )
    sql_preds = consistency._collect_sql_predicates(where_expr)
    expected_leaves = consistency._flatten_expected_leaves(cond_root)
    if not expected_leaves:
        return None
    or_equality_sets = consistency._extract_or_equality_sets(cond_root)

    if not all(
        consistency._leaf_satisfied(leaf, sql_preds, or_equality_sets=or_equality_sets)
        for leaf in expected_leaves
    ):
        return None

    exp_cols = {consistency._norm(lf.get("column")) for lf in expected_leaves}
    for pred in sql_preds:
        if pred.get("subquery") or pred.get("op") in {"EXISTS", "NOT EXISTS"}:
            return None
        pcol = consistency._norm(pred.get("col"))
        if pcol and pcol not in exp_cols:
            return None

    # Map table -> SQL alias if multi-table JOIN query or single-table query uses an alias
    alias_by_table: dict[str, str] = {}
    ref_tables: list[str] = []
    has_alias = False
    for tbl in parsed.find_all(exp.Table):
        if tbl.name:
            ref_tables.append(tbl.name)
            alias_by_table[tbl.name.casefold()] = tbl.alias_or_name
            if tbl.alias:
                has_alias = True
    use_qualifiers = len(set(ref_tables)) > 1

    def _col_expr(tbl: str, col: str) -> exp.Column:
        if (use_qualifiers or has_alias) and tbl and tbl.casefold() in alias_by_table:
            return exp.column(col, table=alias_by_table[tbl.casefold()])
        return exp.column(col)

    def _lit_expr(val) -> exp.Expression:
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return exp.Literal.number(val)
        return exp.Literal.string(str(val))

    def _build_node(node: dict):
        if "logical_operator" in node:
            lop = str(node.get("logical_operator") or "AND").upper()
            raw_children = node.get("conditions") or []
            built_children = []
            for ch in raw_children:
                if not isinstance(ch, dict):
                    return None
                bc = _build_node(ch)
                if bc is None:
                    return None
                if lop == "AND" and isinstance(bc, exp.Or):
                    bc = exp.Paren(this=bc)
                built_children.append(bc)
            if not built_children:
                return None
            if lop == "NOT":
                inner = built_children[0]
                if isinstance(inner, (exp.And, exp.Or)):
                    inner = exp.Paren(this=inner)
                return exp.Not(this=inner)
            if lop == "AND":
                acc = built_children[0]
                for bc in built_children[1:]:
                    acc = exp.and_(acc, bc)
                return acc
            if lop == "OR":
                acc = built_children[0]
                for bc in built_children[1:]:
                    acc = exp.or_(acc, bc)
                return acc
            return None

        if node.get("subquery") is not None:
            return None
        col = str(node.get("column") or "").strip()
        tbl = str(node.get("table") or "").strip()
        op = str(node.get("operator") or "=").upper()
        if not col:
            return None
        ce = _col_expr(tbl, col)

        if op == "=":
            return exp.EQ(this=ce, expression=_lit_expr(node.get("value")))
        if op in {"!=", "<>"}:
            return exp.NEQ(this=ce, expression=_lit_expr(node.get("value")))
        if op == ">":
            return exp.GT(this=ce, expression=_lit_expr(node.get("value")))
        if op == "<":
            return exp.LT(this=ce, expression=_lit_expr(node.get("value")))
        if op == ">=":
            return exp.GTE(this=ce, expression=_lit_expr(node.get("value")))
        if op == "<=":
            return exp.LTE(this=ce, expression=_lit_expr(node.get("value")))
        if op in {"BETWEEN", "NOT BETWEEN"}:
            b = exp.Between(this=ce, low=_lit_expr(node.get("value")), high=_lit_expr(node.get("value_end")))
            return exp.Not(this=b) if op == "NOT BETWEEN" else b
        if op in {"IN", "NOT IN"}:
            vals = [_lit_expr(v) for v in (node.get("values") or [])]
            if not vals:
                return None
            inn = exp.In(this=ce, expressions=vals)
            return exp.Not(this=inn) if op == "NOT IN" else inn
        if op in {"LIKE", "NOT LIKE"}:
            lk = exp.Like(this=ce, expression=_lit_expr(node.get("value")))
            return exp.Not(this=lk) if op == "NOT LIKE" else lk
        if op == "IS NULL":
            return exp.Is(this=ce, expression=exp.Null())
        if op == "IS NOT NULL":
            return exp.Not(this=exp.Is(this=ce, expression=exp.Null()))
        return None

    rebuilt = _build_node(cond_root)
    if rebuilt is None:
        return None

    parsed.set("where", exp.Where(this=rebuilt))
    return parsed.sql(dialect="sqlite")


def _repair_having_from_query_ir(
    generated_sql: str,
    query_plan: dict | None,
    schema: dict,
    resolved_context: dict | None = None,
) -> str | None:
    """
    Deterministically reconstruct GROUP BY + HAVING from authoritative QueryIR
    ONLY when:
      - QueryIR explicitly defines grouping.group_by and grouping.having,
      - QueryIR has no row-level WHERE conditions (conditions is None),
      - generated_sql is a single SELECT referencing the matching table, has no
        HAVING clause, and misplaced the exact HAVING threshold (column, op, value)
        directly into WHERE (e.g., WHERE sales > 10000 instead of GROUP BY ... HAVING SUM(sales) > 10000).
    Never moves unrelated row-level WHERE predicates into HAVING; caller must
    always revalidate via full SQLValidationGate.
    """
    if not generated_sql or not isinstance(query_plan, dict):
        return None
    ir = query_plan.get("query_ir")
    if not isinstance(ir, dict):
        return None
    if ir.get("conditions") is not None:
        return None
    grp = ir.get("grouping") or {}
    gb_items = [g for g in (grp.get("group_by") or []) if isinstance(g, dict) and g.get("column")]
    hav_items = [h for h in (grp.get("having") or []) if isinstance(h, dict) and h.get("column") and h.get("function")]
    if not gb_items or not hav_items:
        return None

    try:
        parsed = sqlglot.parse_one(generated_sql, read="sqlite")
    except Exception:
        return None
    if not isinstance(parsed, exp.Select):
        return None
    if (
        parsed.args.get("with_") is not None
        or parsed.find(exp.Union) is not None
        or parsed.find(exp.Subquery) is not None
        or parsed.args.get("joins")
        or parsed.args.get("having") is not None
    ):
        return None

    where_node = parsed.args.get("where")
    if not isinstance(where_node, exp.Where) or where_node.this is None:
        return None

    from sql.sql_consistency import SQLPlanConsistencyValidator
    consistency = SQLPlanConsistencyValidator(
        sql=generated_sql,
        query_plan=query_plan,
        schema=schema,
        resolved_context=resolved_context,
    )
    sql_preds = consistency._collect_sql_predicates(where_node.this)
    if len(sql_preds) != len(hav_items):
        return None

    for h in hav_items:
        hcol = consistency._norm(h.get("column"))
        hop = str(h.get("operator") or ">").upper()
        hval = h.get("value")
        if not any(
            consistency._norm(p.get("col")) == hcol
            and str(p.get("op") or "").upper() == hop
            and consistency._vals_equal(p.get("val"), hval)
            for p in sql_preds
        ):
            return None

    def _agg_expr(fn: str, col: str) -> exp.Expression:
        cls_map = {
            "SUM": exp.Sum,
            "AVG": exp.Avg,
            "COUNT": exp.Count,
            "MIN": exp.Min,
            "MAX": exp.Max,
        }
        fn_cls = cls_map.get(fn.upper())
        inner = exp.Star() if col == "*" else exp.column(col, quoted=True)
        return fn_cls(this=inner) if fn_cls is not None else exp.Anonymous(this=fn.upper(), expressions=[inner])

    def _lit_expr(val) -> exp.Expression:
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return exp.Literal.number(val)
        return exp.Literal.string(str(val))

    def _cmp_expr(lhs: exp.Expression, op: str, rhs: exp.Expression) -> exp.Expression | None:
        if op == ">":
            return exp.GT(this=lhs, expression=rhs)
        if op == "<":
            return exp.LT(this=lhs, expression=rhs)
        if op == ">=":
            return exp.GTE(this=lhs, expression=rhs)
        if op == "<=":
            return exp.LTE(this=lhs, expression=rhs)
        if op == "=":
            return exp.EQ(this=lhs, expression=rhs)
        if op in {"!=", "<>"}:
            return exp.NEQ(this=lhs, expression=rhs)
        return None

    having_conds: list[exp.Expression] = []
    for h in hav_items:
        agg_node = _agg_expr(str(h["function"]), str(h["column"]))
        cmp_node = _cmp_expr(agg_node, str(h.get("operator") or ">").upper(), _lit_expr(h.get("value")))
        if cmp_node is None:
            return None
        having_conds.append(cmp_node)

    combined_having = having_conds[0]
    for hc in having_conds[1:]:
        combined_having = exp.and_(combined_having, hc)

    parsed.set("where", None)
    parsed.set(
        "group",
        exp.Group(expressions=[exp.column(str(g["column"]), quoted=True) for g in gb_items]),
    )
    parsed.set("having", exp.Having(this=combined_having))

    # Align SELECT projections with grouping columns + any explicitly requested aggregates
    agg_items = [a for a in ((ir.get("aggregation") or {}).get("items") or []) if isinstance(a, dict)]
    sel_exprs: list[exp.Expression] = [
        exp.column(str(g["column"]), quoted=True) for g in gb_items
    ]
    for a in agg_items:
        if a.get("function") and a.get("column"):
            sel_exprs.append(_agg_expr(str(a["function"]), str(a["column"])))
    parsed.set("expressions", sel_exprs)

    return parsed.sql(dialect="sqlite")


# ================================================================
# QUERY REQUEST MODEL
# ================================================================

class QueryRequest(BaseModel):
    query: str | None = None
    question: str | None = None
    workspace_id: str | None = None
    dataset_id: str | None = None
    conversation_id: str | None = None
    expected_revision: int | None = None
    idempotency_key: str | None = None
    preferred_language: str | None = None

    def get_question(self):
        if self.query and self.query.strip():
            return self.query.strip()

        if self.question and self.question.strip():
            return self.question.strip()

        return ""


class ConversationCreateRequest(BaseModel):
    title: str | None = None
    conversation_id: str | None = None
    preferred_language: str | None = None


class ConversationMessageRequest(BaseModel):
    message: str | None = None
    query: str | None = None
    question: str | None = None
    dataset_id: str | None = None
    expected_revision: int | None = None
    idempotency_key: str | None = None
    preferred_language: str | None = None

    def get_question(self):
        for cand in (self.message, self.query, self.question):
            if cand and cand.strip():
                return cand.strip()
        return ""


class WorkspaceCreateRequest(BaseModel):
    name: str
    workspace_id: str | None = None


class AuthRegisterRequest(BaseModel):
    email: str
    password: str
    display_name: str | None = None


class AuthLoginRequest(BaseModel):
    email: str
    password: str


class AuthRefreshRequest(BaseModel):
    refresh_token: str | None = None


class WorkspaceMemberAddRequest(BaseModel):
    email: str | None = None
    user_id: str | None = None
    role: str = "member"


class AdminUserStatusRequest(BaseModel):
    status: str


class AdminUserRoleRequest(BaseModel):
    global_role: str


# ================================================================
# AUTHENTICATION & AUTHORIZATION HELPERS (PHASE 9)
# ================================================================

_WS_READ_ROLES = frozenset({"admin", "owner", "member"})
_WS_WRITE_ROLES = frozenset({"admin", "owner"})


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=refresh_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=int(settings.refresh_token_ttl_days * 86400),
        path="/auth",
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        path="/auth",
    )


def _extract_bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "").strip()
    if not header:
        return None
    parts = header.split(" ", 1)
    if len(parts) != 2 or parts[0].casefold() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def get_current_user(request: Request) -> AuthenticatedUser:
    token = _extract_bearer_token(request)
    if not token:
        auth_service.record_audit_event(
            action="auth_missing_token",
            outcome="denied",
            request_id=request_id_var.get(),
            client_ip=get_client_ip(request, trusted_proxy_headers=settings.trusted_proxy_headers),
            metadata={"path": request.url.path, "method": request.method},
        )
        raise HTTPException(
            status_code=401,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        user = auth_service.verify_access_token(token)
        user_id_var.set(user.user_id)
        return user
    except AuthError as exc:
        logger.warning(
            "auth_failure",
            extra={
                "event": "auth_failure",
                "path": request.url.path,
                "method": request.method,
                "reason": str(exc),
                "client_ip": get_client_ip(request, trusted_proxy_headers=settings.trusted_proxy_headers),
            },
        )
        auth_service.record_audit_event(
            action="auth_invalid_token",
            outcome="denied",
            request_id=request_id_var.get(),
            client_ip=get_client_ip(request, trusted_proxy_headers=settings.trusted_proxy_headers),
            metadata={"path": request.url.path, "method": request.method},
        )
        raise HTTPException(
            status_code=401,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def require_admin(user: AuthenticatedUser) -> AuthenticatedUser:
    if not user.is_admin:
        logger.warning(
            "authorization_denied",
            extra={
                "event": "authorization_denied",
                "user_id": user.user_id,
                "required_role": "admin",
            },
        )
        auth_service.record_audit_event(
            action="admin_access_denied",
            outcome="denied",
            user_id=user.user_id,
            request_id=request_id_var.get(),
        )
        raise HTTPException(status_code=403, detail="Administrator privileges required.")
    return user


def require_workspace_permission(
    workspace_id: str,
    user: AuthenticatedUser,
    allowed_roles: frozenset[str] = _WS_READ_ROLES,
    *,
    action: str = "workspace_access",
) -> str:
    try:
        return auth_service.require_workspace_role(workspace_id, user, allowed_roles)
    except AuthorizationError as exc:
        logger.warning(
            "authorization_denied",
            extra={
                "event": "authorization_denied",
                "user_id": user.user_id,
                "workspace_id": workspace_id,
                "action": action,
            },
        )
        auth_service.record_audit_event(
            action=f"{action}_denied",
            outcome="denied",
            user_id=user.user_id,
            workspace_id=workspace_id,
            request_id=request_id_var.get(),
        )
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def _resolve_authorized_workspace_id(
    requested_workspace_id: str | None,
    user: AuthenticatedUser,
    *,
    require_write: bool = False,
) -> str:
    allowed = _WS_WRITE_ROLES if require_write else _WS_READ_ROLES
    cleaned = requested_workspace_id.strip() if isinstance(requested_workspace_id, str) and requested_workspace_id.strip() else None
    if cleaned:
        require_workspace_permission(cleaned, user, allowed, action="workspace_access")
        return cleaned
    if user.is_admin:
        candidate = active_workspace_id or DatasetRegistry.DEFAULT_WORKSPACE_ID
        try:
            dataset_registry.get_workspace(candidate)
            return candidate
        except WorkspaceNotFoundError:
            return DatasetRegistry.DEFAULT_WORKSPACE_ID
    roles = auth_service.get_accessible_workspace_roles(user)
    for ws_id, role in roles.items():
        if role in allowed:
            return ws_id
    raise HTTPException(status_code=403, detail="No accessible workspace found for this account.")


def _sync_active_cache(workspace_id: str, recovered: dict) -> None:
    global active_workspace_id
    global current_database_path
    global current_schema
    global current_schema_profile

    active_workspace_id = workspace_id
    current_database_path = recovered.get("database_path")
    current_schema = recovered.get("schema") or None
    current_schema_profile = recovered.get("schema_profile")


def _cleanup_after_failed_upload(
    file_paths: list[Path],
    created_tables: list[str],
    db_path: Path | None,
) -> None:
    if db_path is not None:
        for tbl in reversed(created_tables):
            try:
                drop_table_if_exists(tbl, database_path=db_path)
            except Exception:
                pass
    for fp in file_paths:
        cleanup_uploaded_file(fp)


@contextmanager
def database_manager_inspect_lock(db_path: Path):
    """Inspect non-internal SQLite tables under a scoped engine that always closes."""
    with database_engine_scope(db_path) as engine:
        inspector = inspect(engine)
        yield [
            t
            for t in inspector.get_table_names()
            if not str(t).startswith("sqlite_")
        ]


# ================================================================
# ROOT ENDPOINT
# ================================================================

@app.get("/")
def root():
    return {
        "message": "Natural Language to SQL system is running.",
        "status": "active",
    }


@app.get("/health")
def health_check():
    ollama_status = qwen_client.check_status()
    model_ready = bool(ollama_status.get("connected") and ollama_status.get("model_available"))
    db_loaded = False
    schema_loaded = False
    registry_ready = False
    try:
        dataset_registry.initialize()
        registry_ready = True
        recovered = recover_workspace_state(dataset_registry, DatasetRegistry.DEFAULT_WORKSPACE_ID)
        db_loaded = bool(recovered.get("active_tables"))
        schema_loaded = bool(recovered.get("schema"))
    except Exception:
        pass
    return {
        "status": "ok" if registry_ready else "error",
        "environment": settings.app_env,
        "auth_enabled": settings.auth_enabled,
        "registry_ready": registry_ready,
        "model_status": "ready" if model_ready else "degraded",
        "database_loaded": db_loaded,
        "schema_loaded": schema_loaded,
        "ollama": {
            "connected": bool(ollama_status.get("connected")),
            "model_available": bool(ollama_status.get("model_available")),
            "model": ollama_status.get("model"),
            "error": _sanitize_public_error(ollama_status.get("error")) if ollama_status.get("error") else None,
        },
    }


@app.get("/health/live")
def liveness_check():
    return {"status": "alive"}


@app.get("/health/ready")
def readiness_check(response: Response):
    registry_ready = False
    try:
        dataset_registry.initialize()
        registry_ready = True
    except Exception:
        pass
    if not registry_ready:
        response.status_code = 503
        return {
            "status": "not_ready",
            "database_ready": False,
            "model_status": "unknown",
        }
    ollama_status = qwen_client.check_status(timeout=2.0)
    model_ready = bool(ollama_status.get("connected") and ollama_status.get("model_available"))
    return {
        "status": "ready" if model_ready else "degraded",
        "database_ready": True,
        "model_status": "ready" if model_ready else "degraded",
        "model": ollama_status.get("model"),
    }


# ================================================================
# AUTHENTICATION, MEMBERSHIP & ADMIN APIS (PHASE 9)
# ================================================================

@app.post("/auth/register", status_code=201)
def register_account(request: AuthRegisterRequest, http_request: Request, response: Response):
    client_ip = get_client_ip(http_request, trusted_proxy_headers=settings.trusted_proxy_headers)
    try:
        user = auth_service.register_user(
            email=request.email,
            password=request.password,
            display_name=request.display_name,
        )
        # Create a private default workspace for non-admin users so they start cleanly isolated
        if user["global_role"] == "admin":
            dataset_registry.ensure_default_workspace()
            try:
                auth_service.set_workspace_member(
                    workspace_id=DatasetRegistry.DEFAULT_WORKSPACE_ID,
                    user_id=user["user_id"],
                    role="owner",
                    added_by=user["user_id"],
                )
            except Exception:
                pass
        else:
            personal_ws = dataset_registry.create_workspace(
                name=f"{user['display_name']}'s Workspace"
            )
            auth_service.set_workspace_member(
                workspace_id=personal_ws["workspace_id"],
                user_id=user["user_id"],
                role="owner",
                added_by=user["user_id"],
            )

        session = auth_service.issue_session_for_user(
            user["user_id"],
            user_agent=http_request.headers.get("user-agent"),
            client_ip=client_ip,
        )
        _set_refresh_cookie(response, session["refresh_token"])
        auth_service.record_audit_event(
            action="auth_register",
            outcome="success",
            user_id=user["user_id"],
            request_id=request_id_var.get(),
            client_ip=client_ip,
        )
        return {
            "success": True,
            "access_token": session["access_token"],
            "token_type": session["token_type"],
            "expires_in": session["expires_in"],
            "user": session["user"],
        }
    except AuthValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AuthConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/auth/login")
def login_account(request: AuthLoginRequest, http_request: Request, response: Response):
    client_ip = get_client_ip(http_request, trusted_proxy_headers=settings.trusted_proxy_headers)
    try:
        session = auth_service.authenticate(
            email=request.email,
            password=request.password,
            user_agent=http_request.headers.get("user-agent"),
            client_ip=client_ip,
        )
        _set_refresh_cookie(response, session["refresh_token"])
        auth_service.record_audit_event(
            action="auth_login",
            outcome="success",
            user_id=session["user"]["user_id"],
            request_id=request_id_var.get(),
            client_ip=client_ip,
        )
        return {
            "success": True,
            "access_token": session["access_token"],
            "token_type": session["token_type"],
            "expires_in": session["expires_in"],
            "user": session["user"],
        }
    except AuthError as exc:
        logger.warning(
            "login_failed",
            extra={"event": "login_failed", "client_ip": client_ip},
        )
        auth_service.record_audit_event(
            action="auth_login",
            outcome="failure",
            request_id=request_id_var.get(),
            client_ip=client_ip,
        )
        raise HTTPException(
            status_code=401,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def _verify_cookie_csrf_origin(request: Request, action: str) -> None:
    """Block cross-site CSRF requests against cookie-authenticated auth endpoints."""
    allowed_origins = {o.rstrip("/").casefold() for o in settings.cors_allowed_origins}
    origin = request.headers.get("origin", "").strip().rstrip("/")
    sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().casefold()

    if origin and origin.casefold() not in allowed_origins:
        auth_service.record_audit_event(
            action=f"{action}_csrf_blocked",
            outcome="denied",
            request_id=request_id_var.get(),
            client_ip=get_client_ip(request, trusted_proxy_headers=settings.trusted_proxy_headers),
            metadata={"reason": "disallowed_origin"},
        )
        raise HTTPException(status_code=403, detail="Cross-origin request rejected.")

    if sec_fetch_site == "cross-site":
        auth_service.record_audit_event(
            action=f"{action}_csrf_blocked",
            outcome="denied",
            request_id=request_id_var.get(),
            client_ip=get_client_ip(request, trusted_proxy_headers=settings.trusted_proxy_headers),
            metadata={"reason": "cross_site_fetch"},
        )
        raise HTTPException(status_code=403, detail="Cross-site request rejected.")


@app.post("/auth/refresh")
def refresh_account_session(
    http_request: Request,
    response: Response,
    request: AuthRefreshRequest | None = None,
):
    _verify_cookie_csrf_origin(http_request, "auth_refresh")
    client_ip = get_client_ip(http_request, trusted_proxy_headers=settings.trusted_proxy_headers)
    refresh_token = http_request.cookies.get(settings.refresh_cookie_name)
    if not refresh_token and request and request.refresh_token:
        refresh_token = request.refresh_token
    if not refresh_token:
        raise HTTPException(status_code=401, detail="Refresh token required.")
    try:
        session = auth_service.refresh_session(
            refresh_token,
            user_agent=http_request.headers.get("user-agent"),
            client_ip=client_ip,
        )
        _set_refresh_cookie(response, session["refresh_token"])
        return {
            "success": True,
            "access_token": session["access_token"],
            "token_type": session["token_type"],
            "expires_in": session["expires_in"],
            "user": session["user"],
        }
    except AuthError as exc:
        _clear_refresh_cookie(response)
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@app.post("/auth/logout")
def logout_account(http_request: Request, response: Response):
    _verify_cookie_csrf_origin(http_request, "auth_logout")
    bearer = _extract_bearer_token(http_request)
    uid = None
    if bearer:
        try:
            user = auth_service.verify_access_token(bearer)
            uid = user.user_id
            auth_service.revoke_session_by_id(user.session_id)
        except AuthError:
            pass
    cookie_token = http_request.cookies.get(settings.refresh_cookie_name)
    if cookie_token:
        auth_service.revoke_session_by_refresh_token(cookie_token)
    _clear_refresh_cookie(response)
    auth_service.record_audit_event(
        action="auth_logout",
        outcome="success",
        user_id=uid,
        request_id=request_id_var.get(),
        client_ip=get_client_ip(http_request, trusted_proxy_headers=settings.trusted_proxy_headers),
    )
    return {"success": True, "message": "Signed out."}


@app.get("/auth/me")
def get_me(current_user: AuthenticatedUser = Depends(get_current_user)):
    roles = auth_service.get_accessible_workspace_roles(current_user)
    return {
        "success": True,
        "user": current_user.to_public_dict(),
        "workspace_roles": roles,
    }


@app.get("/admin/users")
def admin_list_users(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_admin(current_user)
    users = auth_service.list_users(limit=limit, offset=offset)
    return {"success": True, "count": len(users), "users": users}


@app.patch("/admin/users/{target_user_id}/status")
def admin_update_user_status(
    target_user_id: str,
    request: AdminUserStatusRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_admin(current_user)
    try:
        updated = auth_service.update_user_status(target_user_id, request.status)
        auth_service.record_audit_event(
            action="admin_update_user_status",
            outcome="success",
            user_id=current_user.user_id,
            resource_type="user",
            resource_id=target_user_id,
            request_id=request_id_var.get(),
            metadata={"status": request.status},
        )
        return {"success": True, "user": updated}
    except AuthValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AuthNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.patch("/admin/users/{target_user_id}/role")
def admin_update_user_role(
    target_user_id: str,
    request: AdminUserRoleRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_admin(current_user)
    try:
        updated = auth_service.update_user_global_role(target_user_id, request.global_role)
        auth_service.record_audit_event(
            action="admin_update_user_role",
            outcome="success",
            user_id=current_user.user_id,
            resource_type="user",
            resource_id=target_user_id,
            request_id=request_id_var.get(),
            metadata={"global_role": request.global_role},
        )
        return {"success": True, "user": updated}
    except AuthValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AuthNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/admin/audit-events")
def admin_list_audit_events(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_admin(current_user)
    events = auth_service.list_audit_events(limit=limit, offset=offset)
    return {"success": True, "count": len(events), "events": events}


# ================================================================
# WORKSPACE MANAGEMENT APIS
# ================================================================

@app.post("/workspaces")
def create_workspace(
    request: WorkspaceCreateRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    try:
        ws = dataset_registry.create_workspace(
            name=request.name,
            workspace_id=request.workspace_id,
        )
        auth_service.set_workspace_member(
            workspace_id=ws["workspace_id"],
            user_id=current_user.user_id,
            role="owner",
            added_by=current_user.user_id,
        )
        auth_service.record_audit_event(
            action="workspace_create",
            outcome="success",
            user_id=current_user.user_id,
            workspace_id=ws["workspace_id"],
            request_id=request_id_var.get(),
        )
        ws["user_role"] = "admin" if current_user.is_admin else "owner"
        return {"success": True, "workspace": ws}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))


@app.get("/workspaces")
def list_workspaces(current_user: AuthenticatedUser = Depends(get_current_user)):
    all_workspaces = dataset_registry.list_workspaces()
    if current_user.is_admin:
        visible = [{**ws, "user_role": "admin"} for ws in all_workspaces]
    else:
        role_map = auth_service.get_accessible_workspace_roles(current_user)
        visible = [
            {**ws, "user_role": role_map[ws["workspace_id"]]}
            for ws in all_workspaces
            if ws["workspace_id"] in role_map
        ]
    active_for_user = (
        active_workspace_id
        if any(ws["workspace_id"] == active_workspace_id for ws in visible)
        else (visible[0]["workspace_id"] if visible else None)
    )
    return {
        "success": True,
        "active_workspace_id": active_for_user,
        "workspaces": visible,
    }


@app.get("/workspaces/{workspace_id}")
def get_workspace_details(
    workspace_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    role = require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="workspace_read")
    try:
        recovered = recover_workspace_state(dataset_registry, workspace_id)
    except WorkspaceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))

    return {
        "success": True,
        "user_role": role,
        "workspace": {**recovered["workspace"], "user_role": role},
        "datasets": recovered["active_datasets"],
        "tables": recovered["active_tables"],
        "consistency": {
            "ok": recovered["consistency_ok"],
            "missing_tables": recovered["missing_tables"],
            "unregistered_tables": recovered["unregistered_tables"],
        },
    }


@app.get("/workspaces/{workspace_id}/members")
def list_workspace_members(
    workspace_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_WRITE_ROLES, action="workspace_members_read")
    members = auth_service.list_workspace_members(workspace_id)
    return {"success": True, "workspace_id": workspace_id, "members": members}


@app.post("/workspaces/{workspace_id}/members")
def add_workspace_member(
    workspace_id: str,
    request: WorkspaceMemberAddRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_WRITE_ROLES, action="workspace_members_write")
    try:
        dataset_registry.get_workspace(workspace_id)
        if request.user_id and request.user_id.strip():
            target_user_id = request.user_id.strip()
        elif request.email and request.email.strip():
            target_user_id = auth_service.get_user_by_email(request.email)["user_id"]
        else:
            raise HTTPException(status_code=400, detail="Provide either user_id or email.")
        member = auth_service.set_workspace_member(
            workspace_id=workspace_id,
            user_id=target_user_id,
            role=request.role,
            added_by=current_user.user_id,
        )
        auth_service.record_audit_event(
            action="workspace_member_set",
            outcome="success",
            user_id=current_user.user_id,
            workspace_id=workspace_id,
            resource_type="user",
            resource_id=target_user_id,
            request_id=request_id_var.get(),
            metadata={"role": request.role},
        )
        return {"success": True, "member": member}
    except WorkspaceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AuthNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AuthValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/workspaces/{workspace_id}/members/{member_user_id}")
def delete_workspace_member(
    workspace_id: str,
    member_user_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_WRITE_ROLES, action="workspace_members_delete")
    try:
        auth_service.remove_workspace_member(workspace_id, member_user_id)
        auth_service.record_audit_event(
            action="workspace_member_remove",
            outcome="success",
            user_id=current_user.user_id,
            workspace_id=workspace_id,
            resource_type="user",
            resource_id=member_user_id,
            request_id=request_id_var.get(),
        )
        return {"success": True, "workspace_id": workspace_id, "user_id": member_user_id}
    except AuthNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/workspaces/{workspace_id}/select")
def select_workspace(
    workspace_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    role = require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="workspace_select")
    try:
        recovered = recover_workspace_state(dataset_registry, workspace_id)
    except WorkspaceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))

    _sync_active_cache(workspace_id, recovered)
    return {
        "success": True,
        "user_role": role,
        "workspace": {**recovered["workspace"], "user_role": role},
        "tables": recovered["active_tables"],
        "schema": recovered["schema"],
    }


# ================================================================
# RELATIONSHIP DISCOVERY & CONFIRMATION APIS (PHASE 3)
# ================================================================

@app.get("/workspaces/{workspace_id}/relationships")
def list_workspace_relationships(
    workspace_id: str,
    include_stale: bool = Query(False),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="relationships_read")
    try:
        recovered = recover_workspace_state(dataset_registry, workspace_id)
        relationships = dataset_registry.list_relationships(
            workspace_id,
            include_stale=include_stale,
        )
        graph = recovered.get("relationship_graph")
        return {
            "success": True,
            "workspace_id": workspace_id,
            "schema_fingerprint": (recovered.get("schema") or {}).get("_schema_fingerprint", ""),
            "count": len(relationships),
            "relationships": relationships,
            "declared": [r for r in relationships if r.get("status") == "declared"],
            "suggested": [r for r in relationships if r.get("status") == "suggested"],
            "confirmed": [r for r in relationships if r.get("status") == "confirmed"],
            "rejected": [r for r in relationships if r.get("status") == "rejected"],
            "stale": [r for r in relationships if r.get("status") == "stale"],
            "graph": graph.to_summary() if graph is not None else None,
        }
    except WorkspaceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.post("/workspaces/{workspace_id}/relationships/{relationship_id}/confirm")
def confirm_workspace_relationship(
    workspace_id: str,
    relationship_id: str,
    reconfirm: bool = Query(False),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_WRITE_ROLES, action="relationship_confirm")
    try:
        recovered = recover_workspace_state(dataset_registry, workspace_id)
        rel = dataset_registry.confirm_relationship(
            workspace_id=workspace_id,
            relationship_id=relationship_id,
            active_schema=recovered.get("schema") or {},
            allow_stale_reconfirm=reconfirm,
        )
        refreshed = recover_workspace_state(dataset_registry, workspace_id)
        if active_workspace_id == workspace_id:
            _sync_active_cache(workspace_id, refreshed)
        return {
            "success": True,
            "workspace_id": workspace_id,
            "relationship": rel,
            "graph": refreshed["relationship_graph"].to_summary(),
        }
    except WorkspaceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except RelationshipNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))
    except (StaleRelationshipError, WorkspaceRecoveryError) as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.post("/workspaces/{workspace_id}/relationships/{relationship_id}/reject")
def reject_workspace_relationship(
    workspace_id: str,
    relationship_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_WRITE_ROLES, action="relationship_reject")
    try:
        recover_workspace_state(dataset_registry, workspace_id)
        rel = dataset_registry.reject_relationship(
            workspace_id=workspace_id,
            relationship_id=relationship_id,
        )
        refreshed = recover_workspace_state(dataset_registry, workspace_id)
        if active_workspace_id == workspace_id:
            _sync_active_cache(workspace_id, refreshed)
        return {
            "success": True,
            "workspace_id": workspace_id,
            "relationship": rel,
            "graph": refreshed["relationship_graph"].to_summary(),
        }
    except WorkspaceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except RelationshipNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))


# ================================================================
# PERSISTENT CONVERSATION APIS (PHASE 6)
# ================================================================

@app.post("/workspaces/{workspace_id}/conversations")
def create_workspace_conversation(
    workspace_id: str,
    request: ConversationCreateRequest | None = None,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="conversation_create")
    try:
        recovered = recover_workspace_state(dataset_registry, workspace_id)
        schema = recovered.get("schema") or {}
        graph = recovered.get("relationship_graph")
        active_ds_ids = [
            str(d.get("dataset_id"))
            for d in (recovered.get("active_datasets") or [])
            if isinstance(d, dict) and d.get("dataset_id")
        ]
        conv = dataset_registry.create_conversation(
            workspace_id=workspace_id,
            title=request.title if request else None,
            conversation_id=request.conversation_id if request else None,
            schema_fingerprint=str(schema.get("_schema_fingerprint") or ""),
            relationship_graph_fingerprint=str(
                getattr(graph, "graph_fingerprint", "") if graph is not None else ""
            ),
            active_dataset_ids=active_ds_ids,
            preferred_language=request.preferred_language if request else None,
        )
        return {
            "success": True,
            "workspace_id": workspace_id,
            "conversation": conv,
        }
    except WorkspaceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except (ConversationConflictError, WorkspaceRecoveryError) as error:
        raise HTTPException(status_code=409, detail=str(error))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))


@app.get("/workspaces/{workspace_id}/conversations")
def list_workspace_conversations(
    workspace_id: str,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    include_archived: bool = Query(False),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="conversations_list")
    try:
        listing = dataset_registry.list_conversations(
            workspace_id=workspace_id,
            limit=limit,
            offset=offset,
            include_archived=include_archived,
        )
        return {
            "success": True,
            "workspace_id": workspace_id,
            **listing,
        }
    except WorkspaceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))


@app.get("/workspaces/{workspace_id}/conversations/{conversation_id}")
def get_workspace_conversation(
    workspace_id: str,
    conversation_id: str,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="conversation_read")
    try:
        conv = dataset_registry.get_conversation(
            conversation_id=conversation_id,
            workspace_id=workspace_id,
            limit=limit,
            offset=offset,
        )
        return {
            "success": True,
            "workspace_id": workspace_id,
            "conversation": conv,
        }
    except (WorkspaceNotFoundError, ConversationNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))


@app.get("/workspaces/{workspace_id}/conversations/{conversation_id}/state")
def get_workspace_conversation_state(
    workspace_id: str,
    conversation_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="conversation_state_read")
    try:
        conv = dataset_registry.get_conversation(
            conversation_id=conversation_id,
            workspace_id=workspace_id,
            limit=20,
            offset=0,
        )
        recovered = recover_workspace_state(dataset_registry, workspace_id)
        dstate = DialogueStateManager.from_registry_record(conv)
        state_validation = DialogueStateManager.validate_state_against_workspace(
            dstate,
            recovered,
        )
        if state_validation["state_stale"] and conv.get("status") != "needs_refresh":
            conv = dataset_registry.update_conversation_status(
                conversation_id=conversation_id,
                workspace_id=workspace_id,
                status="needs_refresh",
                clear_pending=not state_validation["pending_valid"],
            )
            dstate = DialogueStateManager.from_registry_record(conv)
        return {
            "success": True,
            "workspace_id": workspace_id,
            "conversation_id": conversation_id,
            "query_revision": dstate.current_revision,
            "status": dstate.status,
            "state": dstate.to_summary(),
            "state_validation": state_validation,
        }
    except (WorkspaceNotFoundError, ConversationNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.post("/workspaces/{workspace_id}/conversations/{conversation_id}/reset")
def reset_workspace_conversation(
    workspace_id: str,
    conversation_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="conversation_reset")
    try:
        recovered = recover_workspace_state(dataset_registry, workspace_id)
        schema = recovered.get("schema") or {}
        graph = recovered.get("relationship_graph")
        active_ds_ids = [
            str(d.get("dataset_id"))
            for d in (recovered.get("active_datasets") or [])
            if isinstance(d, dict) and d.get("dataset_id")
        ]
        conv = dataset_registry.reset_conversation_state(
            conversation_id=conversation_id,
            workspace_id=workspace_id,
            schema_fingerprint=str(schema.get("_schema_fingerprint") or ""),
            relationship_graph_fingerprint=str(
                getattr(graph, "graph_fingerprint", "") if graph is not None else ""
            ),
            active_dataset_ids=active_ds_ids,
        )
        return {
            "success": True,
            "message": "Conversation query context reset.",
            "workspace_id": workspace_id,
            "conversation": conv,
        }
    except (WorkspaceNotFoundError, ConversationNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.delete("/workspaces/{workspace_id}/conversations/{conversation_id}")
def delete_workspace_conversation(
    workspace_id: str,
    conversation_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="conversation_delete")
    try:
        deleted = dataset_registry.delete_conversation(
            conversation_id=conversation_id,
            workspace_id=workspace_id,
        )
        return {
            "success": True,
            "message": f"Conversation '{conversation_id}' deleted.",
            **deleted,
        }
    except (WorkspaceNotFoundError, ConversationNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))


@app.post("/workspaces/{workspace_id}/conversations/{conversation_id}/messages")
def submit_conversation_message(
    workspace_id: str,
    conversation_id: str,
    request: ConversationMessageRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    require_workspace_permission(workspace_id, current_user, _WS_READ_ROLES, action="query_execute")
    q_text = request.get_question()
    if not q_text:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    query_req = QueryRequest(
        query=q_text,
        workspace_id=workspace_id,
        dataset_id=request.dataset_id,
        conversation_id=conversation_id,
        expected_revision=request.expected_revision,
        idempotency_key=request.idempotency_key,
        preferred_language=request.preferred_language,
    )
    return _execute_query_pipeline(query_req, require_explicit_workspace=True)


# ================================================================
# UPLOAD DATASET
# ================================================================

@app.post("/upload")
async def upload_dataset(
    file: UploadFile = File(...),
    workspace_id: str | None = Form(None),
    sheet_name: str | None = Form(None),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    target_ws_id = _resolve_authorized_workspace_id(
        workspace_id,
        current_user,
        require_write=True,
    )
    saved_file_path: Path | None = None
    created_table_name: str | None = None
    ws_db_path: Path | None = None

    try:
        if not file.filename:
            raise DatasetValidationError("Filename is missing.")

        workspace = dataset_registry.get_workspace(target_ws_id)
        ws_db_path = Path(workspace["database_path"])
        cfg = get_dataset_config()

        saved_file_path = save_uploaded_file(file, config=cfg)
        extension = Path(file.filename).suffix.lower()

        dataframe, information = process_dataset(
            str(saved_file_path),
            extension,
            sheet_name=sheet_name,
            original_filename=file.filename,
            config=cfg,
        )

        # Determine safe unique table name without overwriting existing datasets.
        with database_manager_inspect_lock(ws_db_path) as physical_tables:
            registered_tables = dataset_registry.get_all_registered_table_names(target_ws_id)
            all_taken = set(physical_tables) | registered_tables
            if not all_taken:
                table_name = "dataset"
            else:
                table_name = generate_table_name(file.filename, all_taken)

        engine = None
        try:
            _, engine = add_dataset_table(
                dataframe,
                table_name=table_name,
                database_path=ws_db_path,
            )
            created_table_name = table_name
        finally:
            dispose_engine(engine)

        registered_dataset = dataset_registry.register_dataset(
            workspace_id=target_ws_id,
            original_filename=file.filename,
            stored_filename=saved_file_path.name,
            stored_path=str(saved_file_path),
            file_format=information["file_format"],
            table_name=table_name,
            row_count=information["rows"],
            column_count=information["columns"],
            selected_sheet=information.get("selected_sheet"),
            available_sheets=information.get("available_sheets", []),
            column_mapping=information.get("column_mapping", []),
            profile={
                "data_types": information["data_types"],
                "missing_values": information["missing_values"],
                "duplicate_rows": information["duplicate_rows"],
                "completely_empty_rows": information["completely_empty_rows"],
                "unique_value_estimates": information["unique_value_estimates"],
                "missing_value_policy": information["missing_value_policy"],
            },
        )

        recovered = recover_workspace_state(dataset_registry, target_ws_id)
        _sync_active_cache(target_ws_id, recovered)

        schema_manager = SchemaManager(recovered["schema"])
        _get_conversation_manager(target_ws_id).clear_history()
        pending_relationship_confirmations.clear()
        confirmed_relationships.clear()

        return {
            "success": True,
            "message": "Dataset uploaded and processed successfully.",
            "workspace_id": target_ws_id,
            "dataset_id": registered_dataset["dataset_id"],
            "filename": file.filename,
            "file_format": information["file_format"],
            "table_name": table_name,
            "selected_sheet": information.get("selected_sheet"),
            "stored_path": str(saved_file_path),
            "dataset": {
                "dataset_id": registered_dataset["dataset_id"],
                "workspace_id": target_ws_id,
                "filename": file.filename,
                "table_name": table_name,
                "rows": information["rows"],
                "columns": information["columns"],
                "column_names": information["column_names"],
                "original_column_names": information["original_column_names"],
                "column_mapping": information["column_mapping"],
                "data_types": information["data_types"],
                "missing_values": information["missing_values"],
                "duplicate_rows": information["duplicate_rows"],
                "completely_empty_rows": information["completely_empty_rows"],
                "selected_sheet": information.get("selected_sheet"),
                "available_sheets": information.get("available_sheets", []),
                "missing_value_policy": information["missing_value_policy"],
            },
            "database": {
                "path": str(ws_db_path),
                "table": table_name,
            },
            "schema": recovered["schema"],
            "schema_profile": recovered["schema_profile"],
            "tables": schema_manager.get_tables(),
        }

    except WorkspaceNotFoundError as error:
        _cleanup_after_failed_upload(
            [saved_file_path] if saved_file_path else [],
            [created_table_name] if created_table_name else [],
            ws_db_path,
        )
        raise HTTPException(status_code=404, detail=str(error))

    except (DatasetValidationError, ValueError) as error:
        _cleanup_after_failed_upload(
            [saved_file_path] if saved_file_path else [],
            [created_table_name] if created_table_name else [],
            ws_db_path,
        )
        raise HTTPException(status_code=400, detail=str(error))

    except Exception:
        logger.exception("Dataset upload failed for workspace=%s", target_ws_id)
        _cleanup_after_failed_upload(
            [saved_file_path] if saved_file_path else [],
            [created_table_name] if created_table_name else [],
            ws_db_path,
        )
        raise HTTPException(
            status_code=500,
            detail="Dataset processing failed due to an internal processing error.",
        )
    finally:
        try:
            await file.close()
        except Exception:
            pass


# ================================================================
# UPLOAD MULTIPLE DATASETS
# ================================================================

@app.post("/upload-multiple")
async def upload_multiple_datasets(
    files: list[UploadFile] = File(...),
    workspace_id: str | None = Form(None),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    """
    Upload multiple CSV/Excel files into separate tables in the same
    workspace SQLite database without overwriting existing datasets.
    """
    target_ws_id = _resolve_authorized_workspace_id(
        workspace_id,
        current_user,
        require_write=True,
    )
    if not files:
        raise HTTPException(
            status_code=400,
            detail="Please select at least one CSV or Excel file.",
        )

    prepared_datasets = []
    saved_paths: list[Path] = []
    created_tables: list[str] = []
    ws_db_path: Path | None = None

    try:
        workspace = dataset_registry.get_workspace(target_ws_id)
        ws_db_path = Path(workspace["database_path"])
        cfg = get_dataset_config()

        # Validate and process every file before writing any table.
        for upload_file in files:
            if not upload_file.filename:
                raise DatasetValidationError("One of the uploaded files has no filename.")

            extension = Path(upload_file.filename).suffix.lower()
            if extension not in cfg.allowed_extensions:
                raise DatasetValidationError(
                    f"Unsupported file format for '{upload_file.filename}'. "
                    "Upload CSV, XLSX, or XLS files only."
                )

            file_path = save_uploaded_file(upload_file, config=cfg)
            saved_paths.append(file_path)

            dataframe, information = process_dataset(
                str(file_path),
                extension,
                original_filename=upload_file.filename,
                config=cfg,
            )

            prepared_datasets.append({
                "filename": upload_file.filename,
                "stored_path": file_path,
                "dataframe": dataframe,
                "information": information,
            })

        if not prepared_datasets:
            raise DatasetValidationError("No valid datasets were provided.")

        with database_manager_inspect_lock(ws_db_path) as physical_tables:
            registered_tables = dataset_registry.get_all_registered_table_names(target_ws_id)
            taken_tables = list(set(physical_tables) | registered_tables)

        uploaded_datasets = []

        for dataset in prepared_datasets:
            table_name = generate_table_name(
                dataset["filename"],
                taken_tables,
            )

            table_engine = None
            try:
                _, table_engine = add_dataset_table(
                    dataset["dataframe"],
                    table_name,
                    database_path=ws_db_path,
                )
            finally:
                dispose_engine(table_engine)

            created_tables.append(table_name)
            taken_tables.append(table_name)

            information = dataset["information"]
            stored_path: Path = dataset["stored_path"]
            reg = dataset_registry.register_dataset(
                workspace_id=target_ws_id,
                original_filename=dataset["filename"],
                stored_filename=stored_path.name,
                stored_path=str(stored_path),
                file_format=information["file_format"],
                table_name=table_name,
                row_count=information["rows"],
                column_count=information["columns"],
                selected_sheet=information.get("selected_sheet"),
                available_sheets=information.get("available_sheets", []),
                column_mapping=information.get("column_mapping", []),
                profile={
                    "data_types": information["data_types"],
                    "missing_values": information["missing_values"],
                    "duplicate_rows": information["duplicate_rows"],
                    "completely_empty_rows": information["completely_empty_rows"],
                    "unique_value_estimates": information["unique_value_estimates"],
                    "missing_value_policy": information["missing_value_policy"],
                },
            )

            uploaded_datasets.append({
                "dataset_id": reg["dataset_id"],
                "workspace_id": target_ws_id,
                "filename": dataset["filename"],
                "table_name": table_name,
                "rows": information["rows"],
                "columns": information["columns"],
                "column_names": information["column_names"],
                "original_column_names": information["original_column_names"],
                "column_mapping": information["column_mapping"],
                "data_types": information["data_types"],
                "missing_values": information["missing_values"],
                "duplicate_rows": information["duplicate_rows"],
            })

        recovered = recover_workspace_state(dataset_registry, target_ws_id)
        _sync_active_cache(target_ws_id, recovered)

        schema_manager = SchemaManager(recovered["schema"])
        _get_conversation_manager(target_ws_id).clear_history()
        pending_relationship_confirmations.clear()
        confirmed_relationships.clear()

        return {
            "success": True,
            "message": "Multiple datasets uploaded successfully.",
            "workspace_id": target_ws_id,
            "uploaded_datasets": uploaded_datasets,
            "database": {"path": str(ws_db_path)},
            "tables": schema_manager.get_tables(),
            "schema": recovered["schema"],
            "schema_profile": recovered["schema_profile"],
        }

    except WorkspaceNotFoundError as error:
        _cleanup_after_failed_upload(saved_paths, created_tables, ws_db_path)
        raise HTTPException(status_code=404, detail=str(error))

    except (DatasetValidationError, ValueError) as error:
        _cleanup_after_failed_upload(saved_paths, created_tables, ws_db_path)
        raise HTTPException(status_code=400, detail=str(error))

    except Exception:
        logger.exception("Multiple dataset upload failed for workspace=%s", target_ws_id)
        _cleanup_after_failed_upload(saved_paths, created_tables, ws_db_path)
        raise HTTPException(
            status_code=500,
            detail="Multiple dataset processing failed due to an internal processing error.",
        )

    finally:
        for upload_file in files:
            try:
                await upload_file.close()
            except Exception:
                pass


# ================================================================
# DATASET LIFECYCLE APIS
# ================================================================

@app.get("/datasets")
def list_datasets(
    workspace_id: str | None = Query(None),
    include_deleted: bool = Query(False),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    target_ws_id = _resolve_authorized_workspace_id(
        workspace_id,
        current_user,
        require_write=False,
    )
    try:
        datasets = dataset_registry.list_datasets(
            workspace_id=target_ws_id,
            include_deleted=include_deleted,
        )
        return {
            "success": True,
            "workspace_id": target_ws_id,
            "count": len(datasets),
            "datasets": datasets,
        }
    except WorkspaceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))


@app.get("/datasets/{dataset_id}")
def get_dataset_metadata(
    dataset_id: str,
    workspace_id: str | None = Query(None),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    try:
        dataset = dataset_registry.get_dataset(dataset_id, workspace_id=workspace_id)
        require_workspace_permission(dataset["workspace_id"], current_user, _WS_READ_ROLES, action="dataset_read")
        return {"success": True, "dataset": dataset}
    except DatasetNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))


@app.get("/datasets/{dataset_id}/schema")
def get_dataset_schema(
    dataset_id: str,
    workspace_id: str | None = Query(None),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    try:
        dataset = dataset_registry.get_dataset(dataset_id, workspace_id=workspace_id)
        require_workspace_permission(dataset["workspace_id"], current_user, _WS_READ_ROLES, action="dataset_schema_read")
        if dataset["status"] != "active":
            raise HTTPException(status_code=400, detail="Dataset is deleted; restore it before querying schema.")
        recovered = recover_workspace_state(dataset_registry, dataset["workspace_id"])
        table_name = dataset["table_name"]
        if table_name not in recovered["schema"]:
            raise HTTPException(
                status_code=409,
                detail=f"Registered table '{table_name}' is missing from workspace database.",
            )
        scoped_schema = {
            table_name: recovered["schema"][table_name],
            "_relationships": [],
        }
        return {
            "success": True,
            "dataset_id": dataset_id,
            "workspace_id": dataset["workspace_id"],
            "table_name": table_name,
            "schema": scoped_schema,
        }
    except DatasetNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.get("/datasets/{dataset_id}/profile")
def get_dataset_profile(
    dataset_id: str,
    workspace_id: str | None = Query(None),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    try:
        dataset = dataset_registry.get_dataset(dataset_id, workspace_id=workspace_id)
        require_workspace_permission(dataset["workspace_id"], current_user, _WS_READ_ROLES, action="dataset_profile_read")
        recovered = recover_workspace_state(dataset_registry, dataset["workspace_id"])
        live_profile = None
        if recovered.get("schema_profile"):
            live_profile = recovered["schema_profile"].get("tables", {}).get(dataset["table_name"])
        return {
            "success": True,
            "dataset_id": dataset_id,
            "workspace_id": dataset["workspace_id"],
            "table_name": dataset["table_name"],
            "stored_profile": dataset["profile"],
            "column_mapping": dataset["column_mapping"],
            "live_table_profile": live_profile,
        }
    except DatasetNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.delete("/datasets/{dataset_id}")
def delete_dataset(
    dataset_id: str,
    workspace_id: str | None = Query(None),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    try:
        existing = dataset_registry.get_dataset(dataset_id, workspace_id=workspace_id)
        require_workspace_permission(existing["workspace_id"], current_user, _WS_WRITE_ROLES, action="dataset_delete")
        deleted = dataset_registry.soft_delete_dataset(dataset_id, workspace_id=workspace_id)
        recovered = recover_workspace_state(dataset_registry, deleted["workspace_id"])
        if deleted["workspace_id"] == active_workspace_id:
            _sync_active_cache(deleted["workspace_id"], recovered)
        auth_service.record_audit_event(
            action="dataset_delete",
            outcome="success",
            user_id=current_user.user_id,
            workspace_id=deleted["workspace_id"],
            resource_type="dataset",
            resource_id=dataset_id,
            request_id=request_id_var.get(),
        )
        return {
            "success": True,
            "message": f"Dataset '{dataset_id}' soft-deleted.",
            "dataset": deleted,
        }
    except DatasetNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.post("/datasets/{dataset_id}/restore")
def restore_dataset(
    dataset_id: str,
    workspace_id: str | None = Query(None),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    try:
        existing = dataset_registry.get_dataset(dataset_id, workspace_id=workspace_id)
        require_workspace_permission(existing["workspace_id"], current_user, _WS_WRITE_ROLES, action="dataset_restore")
        restored = dataset_registry.restore_dataset(dataset_id, workspace_id=workspace_id)
        recovered = recover_workspace_state(dataset_registry, restored["workspace_id"])
        if restored["workspace_id"] == active_workspace_id:
            _sync_active_cache(restored["workspace_id"], recovered)
        auth_service.record_audit_event(
            action="dataset_restore",
            outcome="success",
            user_id=current_user.user_id,
            workspace_id=restored["workspace_id"],
            resource_type="dataset",
            resource_id=dataset_id,
            request_id=request_id_var.get(),
        )
        return {
            "success": True,
            "message": f"Dataset '{dataset_id}' restored.",
            "dataset": restored,
        }
    except DatasetNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except CrossWorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))


# ================================================================
# GET CURRENT SCHEMA
# ================================================================

@app.get("/schema")
def get_schema(
    workspace_id: str | None = Query(None),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    target_ws_id = _resolve_authorized_workspace_id(
        workspace_id,
        current_user,
        require_write=False,
    )
    try:
        recovered = recover_workspace_state(dataset_registry, target_ws_id)
    except WorkspaceNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error))
    except WorkspaceRecoveryError as error:
        raise HTTPException(status_code=409, detail=str(error))

    if not recovered["active_tables"]:
        raise HTTPException(
            status_code=404,
            detail="No dataset has been uploaded yet.",
        )

    _sync_active_cache(target_ws_id, recovered)
    schema_manager = SchemaManager(recovered["schema"])

    return {
        "success": True,
        "workspace_id": target_ws_id,
        "workspace": recovered["workspace"],
        "datasets": recovered["active_datasets"],
        "schema": recovered["schema"],
        "schema_profile": recovered["schema_profile"],
        "tables": schema_manager.get_tables(),
        "formatted_schema": schema_manager.format_for_llm(),
        "consistency": {
            "ok": recovered["consistency_ok"],
            "missing_tables": recovered["missing_tables"],
            "unregistered_tables": recovered["unregistered_tables"],
        },
    }
# ================================================================
# NATURAL LANGUAGE QUERY
# ================================================================

@app.post("/query")
def execute_natural_language_query(
    request: QueryRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    target_ws_id = _resolve_authorized_workspace_id(
        request.workspace_id,
        current_user,
        require_write=False,
    )
    scoped_req = request.model_copy(update={"workspace_id": target_ws_id})
    return _execute_query_pipeline(scoped_req, require_explicit_workspace=True)


def _execute_query_pipeline(
    request: QueryRequest,
    require_explicit_workspace: bool = False,
):
    global active_workspace_id

    user_question = request.get_question()

    if not user_question:
        raise HTTPException(
            status_code=400,
            detail="Question cannot be empty.",
        )

    explicit_workspace = bool(request.workspace_id and request.workspace_id.strip())
    target_ws_id = (
        request.workspace_id.strip()
        if explicit_workspace
        else (active_workspace_id or DatasetRegistry.DEFAULT_WORKSPACE_ID)
    )

    try:
        recovered = recover_workspace_state(dataset_registry, target_ws_id)
    except WorkspaceNotFoundError as exc:
        if not explicit_workspace and not require_explicit_workspace and target_ws_id != DatasetRegistry.DEFAULT_WORKSPACE_ID:
            target_ws_id = DatasetRegistry.DEFAULT_WORKSPACE_ID
            active_workspace_id = target_ws_id
            try:
                recovered = recover_workspace_state(dataset_registry, target_ws_id)
            except WorkspaceNotFoundError as fallback_exc:
                raise HTTPException(status_code=404, detail=str(fallback_exc)) from fallback_exc
            except WorkspaceRecoveryError as fallback_exc:
                raise HTTPException(status_code=409, detail=str(fallback_exc)) from fallback_exc
        else:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WorkspaceRecoveryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    active_tables = recovered.get("active_tables") or []
    active_schema = recovered.get("schema") or {}
    target_db_path = recovered.get("database_path")
    schema_fingerprint = str(active_schema.get("_schema_fingerprint") or "")
    rel_graph = recovered.get("relationship_graph")
    rel_graph_fp = str(getattr(rel_graph, "graph_fingerprint", "") if rel_graph is not None else "")
    active_ds_ids = [
        str(d.get("dataset_id"))
        for d in (recovered.get("active_datasets") or [])
        if isinstance(d, dict) and d.get("dataset_id")
    ]

    # ------------------------------------------------------------
    # Phase 6: Persistent Conversation Ownership Check (before empty-workspace 400)
    # ------------------------------------------------------------
    conv_id = request.conversation_id.strip() if isinstance(request.conversation_id, str) and request.conversation_id.strip() else None
    conv_mode = conv_id is not None
    conv_record = None
    dialogue_state = None
    state_validation: dict = {"valid": True, "state_stale": False, "reasons": [], "pending_valid": True, "pending_invalid_reason": ""}
    loaded_revision: int | None = None

    if conv_mode:
        try:
            conv_record = dataset_registry.get_conversation(
                conversation_id=conv_id,
                workspace_id=target_ws_id,
                limit=50,
                offset=0,
            )
        except ConversationNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except CrossWorkspaceAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        loaded_revision = int(conv_record.get("current_revision") or 0)
        if request.expected_revision is not None and int(request.expected_revision) != loaded_revision:
            raise HTTPException(
                status_code=409,
                detail=f"Conversation revision conflict: expected {request.expected_revision}, current is {loaded_revision}.",
            )

        if request.idempotency_key:
            dup_msg = dataset_registry.check_conversation_idempotency(
                conv_id,
                target_ws_id,
                request.idempotency_key,
            )
            if dup_msg is not None:
                return {
                    "success": dup_msg.get("processing_status") == "completed",
                    "duplicate_submission": True,
                    "conversation_id": conv_id,
                    "message_id": dup_msg.get("message_id"),
                    "query_revision": dup_msg.get("query_revision"),
                    "workspace_id": target_ws_id,
                    "generated_sql": dup_msg.get("generated_sql"),
                    "result": dup_msg.get("result_metadata"),
                    "message": dup_msg.get("original_message"),
                    "needs_clarification": dup_msg.get("processing_status") == "clarification_required",
                }

    if request.dataset_id:
        try:
            ds_record = dataset_registry.get_dataset(
                request.dataset_id,
                workspace_id=target_ws_id,
            )
        except CrossWorkspaceAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DatasetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        if ds_record.get("status") != "active":
            raise HTTPException(
                status_code=400,
                detail=f"Dataset '{request.dataset_id}' is not active (status={ds_record.get('status')}).",
            )

        tbl_name = ds_record.get("table_name")
        if not tbl_name or tbl_name not in active_schema:
            raise HTTPException(
                status_code=409,
                detail=f"Physical table for dataset '{request.dataset_id}' is missing from workspace '{target_ws_id}'.",
            )
        active_schema = {tbl_name: active_schema[tbl_name]}
    else:
        if not active_tables or not active_schema or target_db_path is None:
            raise HTTPException(
                status_code=400,
                detail="Please upload a dataset before asking a question.",
            )
        _sync_active_cache(target_ws_id, recovered)

    if conv_mode and conv_record is not None:
        dialogue_state = DialogueStateManager.from_registry_record(conv_record)
        state_validation = DialogueStateManager.validate_state_against_workspace(
            dialogue_state,
            recovered,
        )
        if (
            dialogue_state.pending_clarification is not None
            and not state_validation.get("pending_valid", True)
        ):
            # Invalidate expired clarification when schema/relationships changed
            conv_record = dataset_registry.update_conversation_status(
                conversation_id=conv_id,
                workspace_id=target_ws_id,
                status="needs_refresh" if state_validation.get("state_stale") else "active",
                clear_pending=True,
                schema_fingerprint=schema_fingerprint,
                relationship_graph_fingerprint=rel_graph_fp,
            )
            loaded_revision = int(conv_record.get("current_revision") or 0)
            dialogue_state = DialogueStateManager.from_registry_record(conv_record)
            return {
                "success": False,
                "request_id": uuid4().hex[:8],
                "conversation_id": conv_id,
                "query_revision": loaded_revision,
                "workspace_id": target_ws_id,
                "dataset_id": request.dataset_id,
                "error_category": "clarification_required",
                "error_type": "expired_clarification",
                "needs_clarification": True,
                "requires_clarification": True,
                "clarification_type": "stale_context",
                "message": (
                    state_validation.get("pending_invalid_reason")
                    or "The pending clarification expired because the schema or relationship changed. Re-ask your question."
                ),
                "state_validation": state_validation,
                "generated_sql": None,
            }

    ws_conversation_manager = _get_conversation_manager(target_ws_id)
    database_key = _database_key(target_ws_id, target_db_path)
    request_id = uuid4().hex[:8]
    stage = "init"
    prompt_stats: dict = {}
    confirmation_applied = False
    confirmed_relationship = None
    clear_pending_on_commit = False
    override_ir: QueryIR | None = None
    patch_ops: list[dict] = []
    followup_classification: dict = {"is_follow_up": False, "classification": "new_query", "signals": []}
    result_ref_info: dict = {}

    raw_submitted_question = user_question

    if conv_mode and dialogue_state is not None and dialogue_state.pending_clarification is not None:
        clar_res = DialogueStateManager.try_resolve_pending_clarification(
            user_question,
            dialogue_state.pending_clarification,
            active_schema,
        )
        clar_action = clar_res.get("action")
        pc = dialogue_state.pending_clarification

        if clar_action == "confirm_relationship":
            rel_obj = dict(pc.relationship or {})
            rel_id = pc.relationship_id or rel_obj.get("relationship_id")
            if rel_id:
                try:
                    dataset_registry.confirm_relationship(
                        workspace_id=target_ws_id,
                        relationship_id=rel_id,
                        active_schema=active_schema,
                    )
                    recovered = recover_workspace_state(dataset_registry, target_ws_id)
                    active_schema = recovered.get("schema") or active_schema
                    schema_fingerprint = str(active_schema.get("_schema_fingerprint") or "")
                    rel_graph = recovered.get("relationship_graph")
                    rel_graph_fp = str(getattr(rel_graph, "graph_fingerprint", "") if rel_graph is not None else "")
                    if not request.dataset_id:
                        _sync_active_cache(target_ws_id, recovered)
                except (StaleRelationshipError, RelationshipNotFoundError) as rel_err:
                    return {
                        "success": False,
                        "request_id": request_id,
                        "conversation_id": conv_id,
                        "query_revision": loaded_revision,
                        "workspace_id": target_ws_id,
                        "error_category": "clarification_required",
                        "error_type": "stale_relationship",
                        "needs_clarification": True,
                        "clarification_type": "stale_context",
                        "message": str(rel_err),
                        "generated_sql": None,
                    }
            confirmed_relationship = rel_obj
            confirmation_applied = True
            clear_pending_on_commit = True
            user_question = pc.original_question or user_question
            if isinstance(pc.proposed_query_ir, dict):
                override_ir = QueryIR.from_dict(pc.proposed_query_ir)
                override_ir.requires_clarification = False
                override_ir.clarification_type = None
                override_ir.clarification_reasons = []

        elif clar_action == "reject_relationship":
            rel_id = pc.relationship_id or (pc.relationship or {}).get("relationship_id")
            if rel_id:
                try:
                    dataset_registry.reject_relationship(target_ws_id, rel_id)
                except Exception:
                    pass
            rej_msg = "Relationship rejected. It will not be used for JOIN queries unless approved later."
            committed = dataset_registry.record_conversation_turn(
                conversation_id=conv_id,
                workspace_id=target_ws_id,
                user_message=raw_submitted_question,
                normalized_message=raw_submitted_question,
                assistant_message=rej_msg,
                processing_status="completed",
                clarification_status="rejected",
                clear_pending_clarification=True,
                schema_fingerprint=schema_fingerprint,
                relationship_graph_fingerprint=rel_graph_fp,
                expected_revision=loaded_revision,
                update_query_state=False,
                idempotency_key=request.idempotency_key,
            )
            return {
                "success": False,
                "request_id": request_id,
                "conversation_id": conv_id,
                "message_id": committed.get("last_assistant_message_id"),
                "query_revision": committed.get("current_revision"),
                "workspace_id": target_ws_id,
                "needs_clarification": False,
                "clarification_resolved": "rejected",
                "message": rej_msg,
                "generated_sql": None,
            }

        elif clar_action == "select_candidate":
            chosen = clar_res.get("candidate")
            clear_pending_on_commit = True
            user_question = pc.original_question or user_question
            if isinstance(pc.proposed_query_ir, dict):
                override_ir = QueryIR.from_dict(pc.proposed_query_ir)
                override_ir.requires_clarification = False
                override_ir.clarification_type = None
                override_ir.clarification_reasons = []
                # Apply selected column candidate cleanly
                c_str = str(chosen)
                ctbl, _, ccol = c_str.partition(".") if "." in c_str else (
                    (override_ir.required_tables[0] if override_ir.required_tables else ""), "", c_str
                )
                if pc.clarification_type == "ambiguous_aggregation" and override_ir.aggregations:
                    override_ir.aggregations[0].table = ctbl or override_ir.aggregations[0].table
                    override_ir.aggregations[0].column = ccol
                elif pc.clarification_type == "ambiguous_aggregation" and not override_ir.aggregations:
                    from intelligence.query_ir import AggregationSpec as _AggSpec
                    fn = "AVG" if "avg" in user_question.casefold() or "average" in user_question.casefold() else (
                        "SUM" if "sum" in user_question.casefold() or "total" in user_question.casefold() else (
                            "MAX" if "max" in user_question.casefold() else "MIN"
                        )
                    )
                    override_ir.aggregations = [_AggSpec(function=fn, table=ctbl, column=ccol, alias=f"{fn.lower()}_{ccol}")]
                else:
                    from intelligence.query_ir import ProjectionItem as _ProjItem
                    override_ir.projection = [_ProjItem(table=ctbl, column=ccol, provenance="clarified")]
                    override_ir.projection_explicit = True
                    if ctbl and ctbl not in override_ir.required_tables:
                        override_ir.required_tables = [ctbl]

        elif clar_action == "ignore_bare_yes":
            clar_msg = (
                "Your response 'yes' does not specify what action to take. "
                f"Pending question: {pc.message}"
            )
            return {
                "success": False,
                "request_id": request_id,
                "conversation_id": conv_id,
                "query_revision": loaded_revision,
                "workspace_id": target_ws_id,
                "error_category": "clarification_required",
                "needs_clarification": True,
                "requires_clarification": True,
                "clarification_type": pc.clarification_type,
                "message": clar_msg,
                "confirmation_prompt": pc.message,
                "generated_sql": None,
            }

    elif not conv_mode:
        pending_confirmation = pending_relationship_confirmations.get(database_key)
        if pending_confirmation and _is_explicit_relationship_confirmation(
            user_question,
            pending_confirmation.get("relationship", {}),
        ):
            confirmed_relationship = pending_confirmation["relationship"]
            rel_id = confirmed_relationship.get("relationship_id")
            if rel_id:
                try:
                    dataset_registry.confirm_relationship(
                        workspace_id=target_ws_id,
                        relationship_id=rel_id,
                        active_schema=active_schema,
                    )
                    recovered = recover_workspace_state(dataset_registry, target_ws_id)
                    active_schema = recovered.get("schema") or active_schema
                    if not request.dataset_id:
                        _sync_active_cache(target_ws_id, recovered)
                except Exception:
                    pass
            confirmed_relationships.setdefault(database_key, []).append(confirmed_relationship)
            pending_relationship_confirmations.pop(database_key, None)
            user_question = pending_confirmation["original_question"]
            confirmation_applied = True

    try:
        # --------------------------------------------------------
        # 1. Schema manager
        # --------------------------------------------------------
        stage = "schema"
        schema_manager = SchemaManager(active_schema)
        formatted_schema = schema_manager.format_for_llm()

        # --------------------------------------------------------
        # 2. Language processing (Phase 7 multilingual normalization)
        # --------------------------------------------------------
        stage = "language_processing"
        previous_language = None
        if conv_mode and dialogue_state is not None:
            previous_language = (
                getattr(dialogue_state, "last_detected_language", None)
                or getattr(dialogue_state, "preferred_language", None)
            )
        query_processor = QueryProcessor(
            user_question,
            active_schema,
            previous_language=previous_language,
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
        detected_language = str(processed_result.get("detected_language") or "en")
        language_detection = processed_result.get("language_detection") or {}
        multilingual_normalization = processed_result.get("multilingual_normalization") or {}
        req_pref_lang = getattr(request, "preferred_language", None)
        conv_pref_lang = (
            getattr(dialogue_state, "preferred_language", None)
            if (conv_mode and dialogue_state is not None)
            else None
        )
        response_language = resolve_response_language(
            req_pref_lang or conv_pref_lang,
            detected_language,
        )

        if processed_result.get("needs_clarification"):
            clar_reasons = processed_result.get("clarification_reasons") or []
            clar_type = (
                "unknown_language"
                if detected_language == "unknown"
                else "ambiguous_value"
            )
            eng_msg = " ".join(clar_reasons) or "Clarification is required for the submitted question."
            loc_msg = localize_clarification(
                clar_type,
                eng_msg,
                language=response_language,
                details={"candidates": processed_result.get("preserved_literals") or []},
            )
            if conv_mode:
                dataset_registry.record_conversation_turn(
                    conversation_id=conv_id,
                    workspace_id=target_ws_id,
                    user_message=raw_submitted_question,
                    normalized_message=processed_query,
                    assistant_message=loc_msg,
                    processing_status="clarification_required",
                    clarification_status=clar_type,
                    schema_fingerprint=schema_fingerprint,
                    relationship_graph_fingerprint=rel_graph_fp,
                    expected_revision=loaded_revision,
                    update_query_state=False,
                    idempotency_key=request.idempotency_key,
                    source_language=detected_language,
                    preferred_language=req_pref_lang,
                )
            return {
                "success": False,
                "request_id": request_id,
                "conversation_id": conv_id,
                "workspace_id": target_ws_id,
                "dataset_id": request.dataset_id,
                "error_category": "clarification_required",
                "needs_clarification": True,
                "requires_clarification": True,
                "clarification_type": clar_type,
                "message": loc_msg,
                "original_question": raw_submitted_question,
                "processed_query": processed_query,
                "detected_language": detected_language,
                "response_language": response_language,
                "language_detection": language_detection,
                "multilingual_normalization": multilingual_normalization,
                "generated_sql": None,
            }

        # --------------------------------------------------------
        # 3 & 4. Conversation Context & Authoritative IR Update
        # --------------------------------------------------------
        stage = "conversation"
        if conv_mode and dialogue_state is not None:
            # Build bounded prompt turns from persisted messages (last 2 completed Q/SQL turns)
            relevant_context = []
            msgs = dialogue_state.previous_messages or []
            paired_turns = []
            last_user = ""
            for m in msgs:
                if m.get("role") == "user":
                    last_user = str(m.get("original_message") or "")
                elif m.get("role") == "assistant" and m.get("generated_sql"):
                    paired_turns.append({
                        "turn": len(paired_turns) + 1,
                        "original_query": last_user,
                        "generated_sql": m.get("generated_sql"),
                    })

            if override_ir is not None:
                # Resumed from persisted clarification with updated IR
                is_follow_up = dialogue_state.has_successful_query
                followup_classification = {
                    "is_follow_up": is_follow_up,
                    "classification": "clarification_resolved",
                    "signals": ["pending_clarification_resolved"],
                    "confidence": 1.0,
                }
                resolved_context = {
                    "is_follow_up": is_follow_up,
                    "ir_authoritative": True,
                    "resolved_query": processed_query,
                    "previous_sql": dialogue_state.last_successful_sql,
                    "preserved_conditions": [],
                    "current_conditions": [],
                    "merged_conditions": [],
                    "resolution_type": "clarification_resolved",
                }
                resolved_query = processed_query
                relevant_context = paired_turns[-2:] if is_follow_up else []
            else:
                followup_classification = FollowUpClassifier.classify(
                    processed_query,
                    dialogue_state,
                    active_schema,
                )
                is_follow_up = bool(followup_classification.get("is_follow_up", False))
                if is_follow_up:
                    if state_validation.get("state_stale"):
                        reasons_txt = "; ".join(state_validation.get("reasons") or ["Workspace schema changed."])
                        dataset_registry.update_conversation_status(
                            conversation_id=conv_id,
                            workspace_id=target_ws_id,
                            status="needs_refresh",
                            clear_pending=True,
                        )
                        return {
                            "success": False,
                            "request_id": request_id,
                            "conversation_id": conv_id,
                            "query_revision": loaded_revision,
                            "workspace_id": target_ws_id,
                            "error_category": "clarification_required",
                            "error_type": "stale_context",
                            "needs_clarification": True,
                            "requires_clarification": True,
                            "clarification_type": "stale_context",
                            "message": (
                                f"Previous conversation context is no longer valid ({reasons_txt}). "
                                "Reset the query context or ask an independent question."
                            ),
                            "state_validation": state_validation,
                            "generated_sql": None,
                        }

                    result_ref_info = DialogueStateManager.resolve_previous_result_reference(
                        processed_query,
                        dialogue_state,
                    )
                    updater = ConversationalIRUpdater(active_schema, workspace_id=target_ws_id)
                    upd = updater.apply_follow_up(
                        processed_query,
                        dialogue_state.last_successful_query_ir,
                        result_ref=result_ref_info,
                    )
                    if upd.get("needs_clarification"):
                        clar_msg = upd.get("clarification_message") or "Clarification required for follow-up."
                        clar_type = upd.get("clarification_type") or "ambiguous_followup"
                        cands = upd.get("clarification_candidates") or []
                        pc_obj = PendingClarification(
                            clarification_id=f"clar_{uuid4().hex[:10]}",
                            clarification_type=clar_type,
                            workspace_id=target_ws_id,
                            original_question=raw_submitted_question,
                            message=clar_msg,
                            related_tables=list(dialogue_state.required_tables),
                            candidates=cands,
                            proposed_query_ir=upd["updated_ir"].to_dict() if upd.get("updated_ir") else None,
                            schema_fingerprint=schema_fingerprint,
                            created_revision=loaded_revision or 0,
                            status="pending",
                        )
                        committed = dataset_registry.record_conversation_turn(
                            conversation_id=conv_id,
                            workspace_id=target_ws_id,
                            user_message=raw_submitted_question,
                            normalized_message=processed_query,
                            assistant_message=clar_msg,
                            processing_status="clarification_required",
                            clarification_status=clar_type,
                            pending_clarification=pc_obj.to_dict(),
                            schema_fingerprint=schema_fingerprint,
                            relationship_graph_fingerprint=rel_graph_fp,
                            expected_revision=loaded_revision,
                            update_query_state=False,
                            idempotency_key=request.idempotency_key,
                        )
                        return {
                            "success": False,
                            "request_id": request_id,
                            "conversation_id": conv_id,
                            "message_id": committed.get("last_assistant_message_id"),
                            "query_revision": committed.get("current_revision"),
                            "workspace_id": target_ws_id,
                            "error_category": "clarification_required",
                            "needs_clarification": True,
                            "requires_clarification": True,
                            "clarification_type": clar_type,
                            "message": clar_msg,
                            "candidates": cands,
                            "follow_up_classification": followup_classification,
                            "generated_sql": None,
                        }

                    override_ir = upd["updated_ir"]
                    patch_ops = upd.get("patch_ops") or []
                    relevant_context = paired_turns[-2:]
                    resolved_query = processed_query

                    # Reconcile semantic_hints and merged_conditions against authoritative override_ir
                    # so replaced old filter values (e.g. 'CSE' in "instead of CSE, show ECE")
                    # are never sent to PromptBuilder or enforced by SQLValidator._semantic_check.
                    def _collect_ir_leaves(node):
                        if node is None:
                            return []
                        if hasattr(node, "conditions"):
                            out = []
                            for ch in (node.conditions or []):
                                out.extend(_collect_ir_leaves(ch))
                            return out
                        return [node]

                    active_leaves = _collect_ir_leaves(override_ir.where)
                    active_cond_strs = []
                    rebuilt_hints = []
                    for lf in active_leaves:
                        op_s = str(getattr(lf, "operator", "=") or "=").upper()
                        col_s = str(getattr(lf, "column", "") or "")
                        tbl_s = str(getattr(lf, "table", "") or "")
                        val_s = getattr(lf, "value", None)
                        val_end = getattr(lf, "value_end", None)
                        if op_s == "BETWEEN" and val_s is not None and val_end is not None:
                            active_cond_strs.append(f'"{col_s}" BETWEEN {val_s!r} AND {val_end!r}')
                        elif op_s in {"IS NULL", "IS NOT NULL"}:
                            active_cond_strs.append(f'"{col_s}" {op_s}')
                        elif isinstance(val_s, (int, float)) and not isinstance(val_s, bool):
                            active_cond_strs.append(f'"{col_s}" {op_s} {val_s}')
                            rebuilt_hints.append({
                                "type": "numeric_condition",
                                "table": tbl_s,
                                "column": col_s,
                                "operator": op_s,
                                "value": val_s,
                            })
                        elif val_s is not None:
                            active_cond_strs.append(f'"{col_s}" {op_s} {val_s!r}')
                            if op_s == "=":
                                rebuilt_hints.append({
                                    "type": "categorical_value",
                                    "table": tbl_s,
                                    "column": col_s,
                                    "operator": "=",
                                    "value": str(val_s),
                                })

                    semantic_hints = rebuilt_hints
                    resolved_context = {
                        "is_follow_up": True,
                        "ir_authoritative": True,
                        "resolved_query": processed_query,
                        "previous_sql": dialogue_state.last_successful_sql,
                        "preserved_conditions": active_cond_strs,
                        "current_conditions": [],
                        "merged_conditions": active_cond_strs,
                        "patch_operations": patch_ops,
                        "result_reference": result_ref_info,
                        "resolution_type": "ir_ast_contextual",
                    }
                else:
                    relevant_context = []
                    resolved_query = processed_query
                    resolved_context = {
                        "is_follow_up": False,
                        "ir_authoritative": True,
                        "resolved_query": processed_query,
                        "previous_sql": "",
                        "preserved_conditions": [],
                        "current_conditions": [],
                        "merged_conditions": [],
                        "resolution_type": followup_classification.get("classification", "independent"),
                    }
        else:
            conversation_context = ws_conversation_manager.get_context_info(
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

            context_resolver = ContextResolver(
                current_question=processed_query,
                previous_context=relevant_context,
                schema=active_schema,
                semantic_hints=semantic_hints,
            )

            resolved_context = context_resolver.resolve()

            resolved_query = resolved_context.get(
                "resolved_query",
                processed_query,
            )

        # --------------------------------------------------------
        # 4b. Phase 2/6: Question analysis & query planning
        # --------------------------------------------------------
        stage = "query_planning"
        question_analyzer = QuestionAnalyzer(
            active_schema,
            previous_language=previous_language,
        )
        question_analysis = question_analyzer.analyze(processed_query)

        query_planner = QueryPlanner(
            active_schema,
            relationship_graph=recovered.get("relationship_graph") if not request.dataset_id else None,
        )
        if override_ir is not None:
            query_plan = query_planner.build_plan_from_ir(override_ir)
        else:
            query_plan = query_planner.build_plan(question_analysis)

        # Apply a relationship only when the user explicitly confirmed the exact
        # candidate previously presented by this backend for this database.
        if confirmed_relationship is not None:
            if query_plan.get("join", {}).get("approved_path"):
                confirmation_applied = True
            else:
                confirmation_applied = _apply_confirmed_relationship(
                    query_plan,
                    confirmed_relationship,
                )
            if confirmation_applied:
                verified_items = query_plan["join"].get("verified_relationships") or []
                for item in verified_items:
                    if isinstance(item, dict):
                        item["verified"] = True
                if verified_items:
                    confirmed_relationship = verified_items[0]
                    for r in active_schema.get("_relationships", []) or []:
                        if (
                            isinstance(r, dict)
                            and r.get("relationship_id") == confirmed_relationship.get("relationship_id")
                        ):
                            r["verified"] = True
                            r["status"] = "confirmed"

        if query_plan.get("needs_clarification"):
            clarification_message = " ".join(
                query_plan.get("warnings", [])
            ) or "Clarification is required before generating SQL."

            join_info = query_plan.get("join") or {}
            candidates = join_info.get("relationship_candidates") or []
            verified = join_info.get("verified_relationships") or []
            clar_type = query_plan.get("clarification_type") or "relationship_confirmation"
            rel_clar_types = {"relationship_confirmation", "ambiguous_join_path", "disconnected_tables"}
            conf_prompt = None

            if len(candidates) == 1 and not verified:
                conf_prompt = localize_clarification(
                    "relationship_confirmation",
                    _relationship_confirmation_prompt(candidates[0]),
                    language=response_language,
                    details=candidates[0],
                )
                if not conv_mode:
                    pending_relationship_confirmations[database_key] = {
                        "original_question": user_question,
                        "relationship": dict(candidates[0]),
                    }
            else:
                amb_cands_det = [
                    fc.get("candidates")
                    for fc in ((query_plan.get("query_ir") or {}).get("confidence") or [])
                    if isinstance(fc, dict) and fc.get("status") == "ambiguous"
                ]
                clarification_message = localize_clarification(
                    clar_type,
                    clarification_message,
                    language=response_language,
                    details={"candidates": (amb_cands_det[0] if amb_cands_det else [])},
                )

            committed_clar_rev = loaded_revision
            clar_msg_id = None
            if conv_mode:
                amb_cands = [
                    fc.get("candidates")
                    for fc in ((query_plan.get("query_ir") or {}).get("confidence") or [])
                    if isinstance(fc, dict) and fc.get("status") == "ambiguous"
                ]
                flat_cands = candidates[0:1] if (clar_type == "relationship_confirmation" and len(candidates) == 1) else (
                    amb_cands[0] if amb_cands else candidates
                )
                rel_dict = dict(candidates[0]) if (len(candidates) == 1 and not verified) else None
                pc_obj = PendingClarification(
                    clarification_id=f"clar_{uuid4().hex[:10]}",
                    clarification_type=clar_type,
                    workspace_id=target_ws_id,
                    original_question=raw_submitted_question,
                    message=conf_prompt or clarification_message,
                    relationship_id=rel_dict.get("relationship_id") if rel_dict else None,
                    relationship=rel_dict,
                    related_tables=list(query_plan.get("required_tables") or []),
                    candidates=list(flat_cands or []),
                    proposed_query_ir=query_plan.get("query_ir"),
                    schema_fingerprint=schema_fingerprint,
                    created_revision=loaded_revision or 0,
                    status="pending",
                )
                committed = dataset_registry.record_conversation_turn(
                    conversation_id=conv_id,
                    workspace_id=target_ws_id,
                    user_message=raw_submitted_question,
                    normalized_message=processed_query,
                    assistant_message=conf_prompt or clarification_message,
                    processing_status="clarification_required",
                    clarification_status=clar_type,
                    pending_clarification=pc_obj.to_dict(),
                    schema_fingerprint=schema_fingerprint,
                    relationship_graph_fingerprint=rel_graph_fp,
                    expected_revision=loaded_revision,
                    update_query_state=False,
                    idempotency_key=request.idempotency_key,
                    source_language=detected_language,
                    preferred_language=req_pref_lang,
                )
                committed_clar_rev = committed.get("current_revision")
                clar_msg_id = committed.get("last_assistant_message_id")

            return {
                "success": False,
                "request_id": request_id,
                "conversation_id": conv_id,
                "message_id": clar_msg_id,
                "query_revision": committed_clar_rev,
                "workspace_id": target_ws_id,
                "dataset_id": request.dataset_id,
                "error_category": "clarification_required",
                "needs_clarification": True,
                "requires_clarification": True,
                "clarification_type": clar_type,
                "message": clarification_message,
                "relationships": candidates if clar_type in rel_clar_types else [],
                "alternative_paths": join_info.get("alternative_paths", []) if clar_type in rel_clar_types else [],
                "plan_validation": query_plan.get("plan_validation"),
                "confirmation_prompt": conf_prompt,
                "original_question": raw_submitted_question,
                "processed_query": processed_query,
                "resolved_query": resolved_query,
                "detected_language": detected_language,
                "response_language": response_language,
                "language_detection": language_detection,
                "multilingual_normalization": multilingual_normalization,
                "resolved_context": resolved_context,
                "semantic_hints": semantic_hints,
                "question_analysis": question_analysis,
                "query_plan": query_plan,
                "is_follow_up": is_follow_up,
                "follow_up_classification": followup_classification,
                "patch_operations": patch_ops,
                "generated_sql": None,
                "conversation_context": {
                    "is_follow_up": is_follow_up,
                    "relevant_context": relevant_context,
                },
                "conversation_history": ws_conversation_manager.get_history(),
            }

        # --------------------------------------------------------
        # 5. Build the prompt
        # --------------------------------------------------------
        stage = "prompt_construction"
        prompt_builder = PromptBuilder(
            schema=formatted_schema,
            raw_schema=active_schema,
            conversation_history=relevant_context,
            current_question=resolved_query,
            semantic_hints=semantic_hints,
            resolved_context=resolved_context,
            query_plan=query_plan,
            model_context_window=getattr(qwen_client, "num_ctx", 4096),
            max_output_tokens=256,
            pending_clarification=(
                dialogue_state.pending_clarification.to_dict()
                if (conv_mode and dialogue_state and dialogue_state.pending_clarification)
                else None
            ),
            detected_language=detected_language,
            normalized_question=processed_query,
        )

        prompt = prompt_builder.build_prompt()
        prompt_stats = dict(getattr(prompt_builder, "last_prompt_stats", {}) or {})
        logger.info(
            "request_id=%s stage=%s model=%s prompt_chars=%s est_tokens=%s budget=%s",
            request_id,
            stage,
            getattr(qwen_client, "model_name", "unknown"),
            prompt_stats.get("chars", len(prompt)),
            prompt_stats.get("estimated_tokens"),
            prompt_stats.get("budget_tokens"),
        )

        # --------------------------------------------------------
        # 6. Phase 3: Generate initial SQL
        # --------------------------------------------------------
        stage = "sql_generation"
        sql_generator = SQLGenerator(
            qwen_client,
            max_new_tokens=256,
        )

        try:
            generated_sql = sql_generator.generate(
                question=resolved_query,
                plan=query_plan,
                schema=active_schema,
                prompt=prompt,
            )
        except ValueError as clarification_error:
            return {
                "success": False,
                "request_id": request_id,
                "conversation_id": conv_id,
                "query_revision": loaded_revision,
                "workspace_id": target_ws_id,
                "dataset_id": request.dataset_id,
                "error_category": "clarification_required",
                "needs_clarification": True,
                "message": str(clarification_error),
                "original_question": raw_submitted_question,
                "processed_query": processed_query,
                "resolved_query": resolved_query,
                "resolved_context": resolved_context,
                "semantic_hints": semantic_hints,
                "question_analysis": question_analysis,
                "query_plan": query_plan,
                "is_follow_up": is_follow_up,
                "generated_sql": None,
                "conversation_context": {
                    "is_follow_up": is_follow_up,
                    "relevant_context": relevant_context,
                },
                "conversation_history": ws_conversation_manager.get_history(),
            }

        generated_sql = _normalize_generated_sql(
            sql=generated_sql,
            schema=active_schema,
            semantic_hints=semantic_hints,
        )

        original_generated_sql = generated_sql

        has_plan_aggregation = bool(
            isinstance(query_plan, dict)
            and (
                (query_plan.get("aggregation") or {}).get("items")
                or (query_plan.get("aggregation") or {}).get("having")
                or (query_plan.get("aggregation") or {}).get("group_by")
                or query_plan.get("operation") in {"ranking", "having", "group"}
            )
        )
        if conv_mode and override_ir is not None and not has_plan_aggregation:
            requested_projection = (
                [p.column for p in override_ir.projection if p.column]
                if override_ir.projection_explicit
                else []
            )
        else:
            requested_projection = (
                []
                if has_plan_aggregation
                else _get_requested_projection(
                    processed_query,
                    active_schema,
                )
            )

        retry_used = False
        deterministic_repair_used = False
        resolved_conditions_applied = False
        correction_reason = []

        # --------------------------------------------------------
        # 7. Phase 3: Validation gate & bounded LLM correction
        # --------------------------------------------------------

        approved_for_gate = list(
            (recovered.get("relationship_graph").approved_edges if recovered.get("relationship_graph") else [])
        )
        for vr in (query_plan.get("join") or {}).get("verified_relationships") or []:
            if isinstance(vr, dict) and vr not in approved_for_gate:
                approved_for_gate.append(vr)

        validation_gate = SQLValidationGate(
            schema=active_schema,
            approved_relationships=approved_for_gate,
            query_plan=query_plan,
            resolved_context=resolved_context,
            extra_validators={
                "projection": lambda sql: _validate_requested_projection(
                    sql,
                    requested_projection,
                ),
                "aggregation": lambda sql: _validate_aggregation_intent(
                    sql,
                    processed_query,
                    active_schema,
                    query_plan=query_plan,
                    semantic_hints=semantic_hints,
                ),
            },
        )

        def _normalize_candidate(sql_candidate: str) -> str:
            return _normalize_generated_sql(
                sql=sql_candidate,
                schema=active_schema,
                semantic_hints=semantic_hints,
            )

        sql_corrector = SQLCorrector(
            llm_client=qwen_client,
            max_attempts=1,
            max_new_tokens=256,
            gate=validation_gate,
            normalizer=_normalize_candidate,
            correction_prompt_builder=prompt_builder.build_correction_prompt,
        )

        correction_result = sql_corrector.correct(
            question=resolved_query,
            plan=query_plan,
            schema=active_schema,
            sql=generated_sql,
            semantic_hints=semantic_hints,
            original_prompt=prompt,
        )

        retry_used = correction_result.get("attempts", 0) > 0
        correction_trace = correction_result.get("trace", [])
        initial_errors = (
            correction_trace[0].get("validation", {}).get("errors", [])
            if correction_trace
            else []
        )
        if retry_used and initial_errors:
            correction_reason.extend(initial_errors)

        gate_result = correction_result.get("validation", {})
        validations = gate_result.get("validations", {})
        gate_valid = bool(correction_result.get("valid", False))

        if gate_valid:
            generated_sql = correction_result["sql"]
        else:
            generated_sql = correction_result.get("last_sql") or generated_sql

        # --------------------------------------------------------
        # 7b. Schema-grounded semantic table-selection repair
        # --------------------------------------------------------

        if not gate_valid:
            semantic_table_sql = _repair_single_table_from_semantic_hints(
                sql=generated_sql,
                schema=active_schema,
                semantic_hints=semantic_hints,
            )

            if semantic_table_sql:
                semantic_table_sql = _normalize_candidate(semantic_table_sql)
                semantic_table_gate = validation_gate.validate(
                    semantic_table_sql,
                    semantic_hints=semantic_hints,
                )

                if semantic_table_gate.get("valid", False):
                    generated_sql = semantic_table_sql
                    gate_result = semantic_table_gate
                    validations = semantic_table_gate.get("validations", {})
                    gate_valid = True
                    deterministic_repair_used = True
                    correction_reason.append(
                        "Schema-grounded semantic table-selection repair applied."
                    )

        # --------------------------------------------------------
        # 7c. Query-IR Boolean precedence deterministic repair
        # --------------------------------------------------------

        if (
            not gate_valid
            and validations.get("syntax", {}).get("valid")
            and validations.get("schema", {}).get("valid")
            and validations.get("relationship", {}).get("valid")
            and not validations.get("consistency", {}).get("valid", True)
        ):
            bool_repaired_sql = _repair_boolean_where_from_query_ir(
                generated_sql=generated_sql,
                query_plan=query_plan,
                schema=active_schema,
                resolved_context=resolved_context,
            )

            if bool_repaired_sql:
                bool_repaired_sql = _normalize_candidate(bool_repaired_sql)
                bool_gate = validation_gate.validate(
                    bool_repaired_sql,
                    semantic_hints=semantic_hints,
                )

                if bool_gate.get("valid", False):
                    generated_sql = bool_repaired_sql
                    gate_result = bool_gate
                    validations = bool_gate.get("validations", {})
                    gate_valid = True
                    deterministic_repair_used = True
                    correction_reason.append(
                        "Query-IR-grounded Boolean precedence repair applied and revalidated."
                    )

        # --------------------------------------------------------
        # 7c2. Query-IR HAVING / GROUP BY guarded deterministic repair
        # --------------------------------------------------------

        if (
            not gate_valid
            and validations.get("syntax", {}).get("valid")
            and validations.get("schema", {}).get("valid")
            and validations.get("relationship", {}).get("valid")
            and not validations.get("consistency", {}).get("valid", True)
        ):
            having_repaired_sql = _repair_having_from_query_ir(
                generated_sql=generated_sql,
                query_plan=query_plan,
                schema=active_schema,
                resolved_context=resolved_context,
            )
            if having_repaired_sql:
                having_repaired_sql = _normalize_candidate(having_repaired_sql)
                having_gate = validation_gate.validate(
                    having_repaired_sql,
                    semantic_hints=semantic_hints,
                )
                if having_gate.get("valid", False):
                    generated_sql = having_repaired_sql
                    gate_result = having_gate
                    validations = having_gate.get("validations", {})
                    gate_valid = True
                    deterministic_repair_used = True
                    correction_reason.append(
                        "Query-IR-grounded HAVING and GROUP BY alignment applied and revalidated."
                    )

        # --------------------------------------------------------
        # 8. Projection fallback
        # --------------------------------------------------------

        if (
            not gate_valid
            and requested_projection
            and (
                not validations.get("projection", {}).get("valid", False)
                or not validations.get("schema", {}).get("valid", False)
            )
        ):
            fallback_sql = _build_projection_fallback(
                generated_sql=generated_sql,
                requested_columns=requested_projection,
                schema=active_schema,
            )

            if fallback_sql:
                fallback_sql = _normalize_candidate(fallback_sql)
                fallback_gate = validation_gate.validate(
                    fallback_sql,
                    semantic_hints=semantic_hints,
                )

                if fallback_gate.get("valid", False):
                    generated_sql = fallback_sql
                    gate_result = fallback_gate
                    validations = fallback_gate.get("validations", {})
                    gate_valid = True

                    correction_reason.append(
                        "Schema-driven projection fallback applied."
                    )

        # --------------------------------------------------------
        # 9. Deterministic SQL repair
        # --------------------------------------------------------

        if (
            not gate_valid
            and requested_projection
        ):
            repaired_sql = _build_deterministic_sql_repair(
                generated_sql=generated_sql,
                requested_columns=requested_projection,
                schema=active_schema,
                resolved_context=resolved_context,
            )

            if repaired_sql:
                repaired_sql = _normalize_candidate(repaired_sql)
                repaired_gate = validation_gate.validate(
                    repaired_sql,
                    semantic_hints=semantic_hints,
                )

                if repaired_gate.get("valid", False):
                    generated_sql = repaired_sql
                    gate_result = repaired_gate
                    validations = repaired_gate.get("validations", {})
                    gate_valid = True

                    deterministic_repair_used = True

                    correction_reason.append(
                        "Deterministic SQL repair passed validation."
                    )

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
                schema=active_schema,
                resolved_context=resolved_context,
            )

            if enforced_sql is not None:
                enforced_sql = _normalize_candidate(enforced_sql)
                enforced_gate = validation_gate.validate(
                    enforced_sql,
                    semantic_hints=semantic_hints,
                )

                if enforced_gate.get("valid", False):
                    if enforced_sql != generated_sql:
                        correction_reason.append(
                            "Authoritative resolved conditions applied."
                        )

                    generated_sql = enforced_sql
                    gate_result = enforced_gate
                    validations = enforced_gate.get("validations", {})
                    gate_valid = True
                    resolved_conditions_applied = True

                else:
                    correction_reason.append(
                        "Resolved-condition enforcement was not applied "
                        "because the resulting SQL failed validation."
                    )

        # --------------------------------------------------------
        # 10b. Authoritative Conversational QueryIR AST alignment
        # --------------------------------------------------------

        if (
            not gate_valid
            and conv_mode
            and resolved_context.get("ir_authoritative")
            and isinstance(query_plan.get("query_ir"), dict)
        ):
            target_ir_obj = QueryIR.from_dict(query_plan["query_ir"])
            ast_repaired_sql = apply_ir_clauses_to_sql_ast(
                sql=generated_sql,
                ir=target_ir_obj,
                schema=active_schema,
            )
            if ast_repaired_sql:
                ast_repaired_sql = _normalize_candidate(ast_repaired_sql)
                ast_gate = validation_gate.validate(
                    ast_repaired_sql,
                    semantic_hints=semantic_hints,
                )
                if ast_gate.get("valid", False):
                    generated_sql = ast_repaired_sql
                    gate_result = ast_gate
                    validations = ast_gate.get("validations", {})
                    gate_valid = True
                    deterministic_repair_used = True
                    correction_reason.append(
                        "AST-aware conversational QueryIR synchronization applied and revalidated."
                    )

        # --------------------------------------------------------
        # 11. Final validation gate
        # --------------------------------------------------------

        if not gate_valid:
            val_stage = str(gate_result.get("stage") or "validation")
            val_error_type = str(gate_result.get("error_type") or "sql_validation_failure")
            safe_msg = _sanitize_public_error(
                gate_result.get("error"),
                fallback="Generated SQL could not pass validation. The query was not executed.",
            )
            return {
                "success": False,
                "request_id": request_id,
                "conversation_id": conv_id,
                "query_revision": loaded_revision,
                "workspace_id": target_ws_id,
                "dataset_id": request.dataset_id,
                "error_category": "sql_validation_failure",
                "error_type": val_error_type,
                "stage": val_stage,
                "needs_clarification": bool(
                    correction_result.get("needs_clarification", False)
                ),
                "message": localize_error(
                    val_error_type,
                    "Generated SQL could not pass validation. The query was not executed.",
                    language=response_language,
                ),
                "validation_error": safe_msg,
                "original_question": raw_submitted_question,
                "processed_query": processed_query,
                "resolved_query": resolved_query,
                "detected_language": detected_language,
                "response_language": response_language,
                "language_detection": language_detection,
                "multilingual_normalization": multilingual_normalization,
                "resolved_context": resolved_context,
                "semantic_hints": semantic_hints,
                "question_analysis": question_analysis,
                "query_plan": query_plan,
                "requested_projection": requested_projection,
                "original_generated_sql": original_generated_sql,
                "generated_sql": generated_sql,
                "retry_used": retry_used,
                "deterministic_repair_used": deterministic_repair_used,
                "resolved_conditions_applied": resolved_conditions_applied,
                "correction_reason": correction_reason,
                "sql_correction": {
                    "attempts": correction_result.get("attempts", 0),
                    "trace": correction_trace,
                },
                "validations": validations,
                "inference_metrics": {
                    "prompt": prompt_stats,
                    "ollama": getattr(qwen_client, "last_stats", {}),
                },
                "conversation_context": {
                    "is_follow_up": is_follow_up,
                    "relevant_context": relevant_context,
                },
                "conversation_history": ws_conversation_manager.get_history(),
            }

        # --------------------------------------------------------
        # 12. Phase 5: Execute validated SQL (hardened SQLite)
        # --------------------------------------------------------
        stage = "sql_execution"
        exec_cfg = get_execution_config()
        authorized_tables = [
            tbl for tbl in active_schema.keys()
            if isinstance(tbl, str) and not tbl.startswith("_")
        ]
        query_executor = QueryExecutor(
            str(target_db_path),
            max_rows=exec_cfg.max_output_rows,
            max_columns=exec_cfg.max_output_columns,
            timeout=exec_cfg.max_execution_time_s,
            allowed_tables=authorized_tables,
            workspace_id=target_ws_id,
            enforce_path_containment=True,
            allowed_roots=[
                dataset_registry.workspaces_dir,
                dataset_registry.registry_path.parent,
                database_manager.DATABASE_DIRECTORY,
            ],
            allowed_exact_paths=[database_manager.DATABASE_PATH],
            config=exec_cfg,
            execution_semaphore=get_execution_semaphore(exec_cfg.max_concurrent_executions),
        )

        execution_result = query_executor.execute(
            generated_sql
        )

        # --------------------------------------------------------
        # 12b. Phase 4: Verify execution result & generate answer
        # --------------------------------------------------------

        verification_plan = (
            {"requested_columns": requested_projection}
            if requested_projection
            else {}
        )
        verification = ResultVerifier().verify(
            execution_result,
            plan=verification_plan,
        )

        language = response_language
        answer = AnswerGenerator().generate(
            question=user_question,
            execution_result=execution_result,
            verification=verification,
            language=language,
        )

        # --------------------------------------------------------
        # 13. Process results
        # --------------------------------------------------------

        result_processor = ResultProcessor(
            execution_result,
            generated_sql,
            query_plan=query_plan,
        )

        processed_result_data = result_processor.process()

        # --------------------------------------------------------
        # 14. Explain SQL
        # --------------------------------------------------------

        sql_explainer = SQLExplainer(generated_sql, language=language)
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

        overall_success = bool(
            execution_result.get("success", False)
            and verification.get("verified", False)
        )

        persisted_msg_id = None
        persisted_revision = loaded_revision
        persisted_result_meta = None
        persisted_ir_summary = None

        if overall_success:
            if conv_mode:
                final_ir_dict = query_plan.get("query_ir") if isinstance(query_plan.get("query_ir"), dict) else None
                final_ir_obj = QueryIR.from_dict(final_ir_dict) if final_ir_dict else override_ir
                meta_obj = DialogueStateManager.build_result_metadata(
                    processed_result=processed_result_data,
                    execution_result=execution_result,
                    generated_sql=generated_sql,
                    ir=final_ir_obj,
                    query_revision=(loaded_revision or 0) + 1,
                )
                persisted_result_meta = meta_obj.to_dict()
                approved_rel_ids = list(dict.fromkeys(
                    str(r.get("relationship_id"))
                    for r in ((query_plan.get("join") or {}).get("verified_relationships") or [])
                    if isinstance(r, dict) and r.get("relationship_id")
                ))
                asst_text = str(
                    (answer or {}).get("answer")
                    or (explanation or {}).get("summary")
                    or f"Executed query returning {meta_obj.row_count} row(s)."
                )
                try:
                    committed_turn = dataset_registry.record_conversation_turn(
                        conversation_id=conv_id,
                        workspace_id=target_ws_id,
                        user_message=raw_submitted_question,
                        normalized_message=processed_query,
                        assistant_message=asst_text,
                        processing_status="completed",
                        clarification_status="resolved" if clear_pending_on_commit else None,
                        generated_sql=generated_sql,
                        query_ir=final_ir_dict,
                        query_plan=query_plan,
                        last_successful_sql=generated_sql,
                        last_successful_question=user_question,
                        selected_tables=list(query_plan.get("tables") or []),
                        approved_relationship_ids=approved_rel_ids,
                        clear_pending_clarification=True,
                        result_metadata=persisted_result_meta,
                        active_dataset_ids=active_ds_ids,
                        schema_fingerprint=schema_fingerprint,
                        relationship_graph_fingerprint=rel_graph_fp,
                        expected_revision=loaded_revision,
                        update_query_state=True,
                        idempotency_key=request.idempotency_key,
                        conversation_status="active",
                        source_language=detected_language,
                        preferred_language=req_pref_lang,
                    )
                    persisted_msg_id = committed_turn.get("last_assistant_message_id")
                    persisted_revision = committed_turn.get("current_revision")
                    persisted_ir_summary = (committed_turn.get("state") or {}).get("query_ir")
                except ConversationConflictError as conflict_err:
                    raise HTTPException(status_code=409, detail=str(conflict_err)) from conflict_err
            else:
                result_summary = {
                    "result_type": processed_result_data.get(
                        "result_type"
                    ),
                    "row_count": processed_result_data.get(
                        "row_count",
                        0,
                    ),
                }

                ws_conversation_manager.add_query(
                    original_query=user_question,
                    processed_query=processed_query,
                    generated_sql=generated_sql,
                    result_summary=result_summary,
                )

        # --------------------------------------------------------
        # 17. Response
        # --------------------------------------------------------

        ollama_stats = dict(getattr(qwen_client, "last_stats", {}) or {})
        logger.info(
            "request_id=%s stage=completed success=%s model=%s inference_s=%s prompt_tokens=%s eval_tokens=%s",
            request_id,
            overall_success,
            ollama_stats.get("model", getattr(qwen_client, "model_name", "unknown")),
            ollama_stats.get("elapsed_s"),
            ollama_stats.get("prompt_eval_count"),
            ollama_stats.get("eval_count"),
        )

        exec_err_type = execution_result.get("error_type") if not execution_result.get("success", False) else None
        top_error_category = (
            None
            if overall_success
            else (
                "execution_timeout"
                if exec_err_type == "execution_timeout"
                else (
                    "sql_execution_failure"
                    if not execution_result.get("success", False)
                    else "result_verification_failure"
                )
            )
        )
        top_message = (
            None
            if overall_success
            else localize_error(
                exec_err_type or "result_verification_failure",
                (
                    _sanitize_public_error(execution_result.get("error"), fallback="Query execution failed.")
                    if not execution_result.get("success", False)
                    else _sanitize_public_error("; ".join(verification.get("errors") or []), fallback="Result verification failed.")
                ),
                language=response_language,
            )
        )

        return {
            "success": overall_success,
            "request_id": request_id,
            "conversation_id": conv_id,
            "message_id": persisted_msg_id,
            "query_revision": persisted_revision,
            "workspace_id": target_ws_id,
            "dataset_id": request.dataset_id,
            "error_category": top_error_category,
            "error_type": (
                None
                if overall_success
                else (exec_err_type or "result_verification_failure")
            ),
            "stage": (
                "complete"
                if overall_success
                else (
                    execution_result.get("stage", "database_execution")
                    if not execution_result.get("success", False)
                    else "result_verification"
                )
            ),
            "message": top_message,
            "needs_clarification": False,
            "relationship_confirmation": {
                "applied": bool(confirmation_applied),
                "relationship": confirmed_relationship if confirmation_applied else None,
                "scope": "workspace_persistent" if conv_mode else "current_database_session",
            },
            "original_question": raw_submitted_question,
            "processed_query": processed_query,
            "resolved_query": resolved_query,
            "detected_language": detected_language,
            "response_language": response_language,
            "language_detection": language_detection,
            "multilingual_normalization": multilingual_normalization,
            "resolved_context": resolved_context,
            "semantic_hints": semantic_hints,
            "question_analysis": question_analysis,
            "query_plan": query_plan,
            "query_ir_summary": persisted_ir_summary or query_plan.get("query_ir"),
            "is_follow_up": is_follow_up,
            "follow_up_classification": followup_classification,
            "patch_operations": patch_ops,
            "result_metadata": persisted_result_meta,
            "state_validation": state_validation,
            "retry_used": retry_used,
            "deterministic_repair_used": deterministic_repair_used,
            "resolved_conditions_applied": resolved_conditions_applied,
            "correction_reason": correction_reason,
            "sql_correction": {
                "attempts": correction_result.get("attempts", 0),
                "trace": correction_trace,
            },
            "requested_projection": requested_projection,
            "original_generated_sql": original_generated_sql,
            "generated_sql": generated_sql,
            "validations": validations,
            "execution": execution_result,
            "verification": verification,
            "answer": answer,
            "result": processed_result_data,
            "explanation": explanation,
            "visualization": visualization,
            "inference_metrics": {
                "prompt": prompt_stats,
                "ollama": ollama_stats,
            },
            "conversation_context": {
                "is_follow_up": is_follow_up,
                "relevant_context": relevant_context,
            },
            "conversation_history": ws_conversation_manager.get_history(),
        }

    except HTTPException:
        raise

    except PromptBudgetExceededError as error:
        logger.warning(
            "request_id=%s stage=%s error_category=prompt_too_large est_tokens=%s budget=%s",
            request_id,
            stage,
            error.estimated_tokens,
            error.budget_tokens,
        )
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "detail": str(error),
                "message": str(error),
                "error_category": "prompt_too_large",
                "error_type": "resource_limit_exceeded",
                "stage": stage,
                "request_id": request_id,
                "estimated_tokens": error.estimated_tokens,
                "budget_tokens": error.budget_tokens,
            },
        )

    except (OllamaConnectionError, OllamaModelNotFoundError) as error:
        logger.error(
            "request_id=%s stage=%s model=%s error_category=model_unavailable msg=%s",
            request_id,
            stage,
            getattr(qwen_client, "model_name", "unknown"),
            error,
        )
        return JSONResponse(
            status_code=503,
            content={
                "success": False,
                "detail": _sanitize_public_error(str(error)),
                "message": _sanitize_public_error(str(error)),
                "error_category": "model_unavailable",
                "error_type": "model_unavailable",
                "stage": stage,
                "request_id": request_id,
            },
        )

    except OllamaTimeoutError as error:
        logger.error(
            "request_id=%s stage=%s model=%s error_category=model_timeout prompt_chars=%s",
            request_id,
            stage,
            getattr(qwen_client, "model_name", "unknown"),
            prompt_stats.get("chars"),
        )
        return JSONResponse(
            status_code=504,
            content={
                "success": False,
                "detail": str(error),
                "message": str(error),
                "error_category": "model_timeout",
                "error_type": "model_timeout",
                "stage": stage,
                "request_id": request_id,
            },
        )

    except OllamaInferenceError as error:
        logger.error(
            "request_id=%s stage=%s model=%s error_category=invalid_model_response msg=%s",
            request_id,
            stage,
            getattr(qwen_client, "model_name", "unknown"),
            error,
        )
        return JSONResponse(
            status_code=502,
            content={
                "success": False,
                "detail": _sanitize_public_error(str(error)),
                "message": _sanitize_public_error(str(error)),
                "error_category": "invalid_model_response",
                "error_type": "invalid_model_response",
                "stage": stage,
                "request_id": request_id,
            },
        )

    except Exception:
        logger.exception(
            "request_id=%s stage=%s error_category=internal_error",
            request_id,
            stage,
        )
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "detail": "An unexpected internal error occurred while processing the query.",
                "message": "An unexpected internal error occurred while processing the query.",
                "error_category": "internal_error",
                "error_type": "internal_error",
                "stage": stage,
                "request_id": request_id,
            },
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

