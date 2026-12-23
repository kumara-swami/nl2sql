from __future__ import annotations

from dataclasses import dataclass
import os


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float, minimum: float = 0.01) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().casefold()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


@dataclass(frozen=True)
class ExecutionSecurityConfig:
    """
    Centralized resource, complexity, and security configuration for SQL
    validation and SQLite execution (Intel i5 13th Gen / 8 GB RAM CPU host).
    """

    max_execution_time_s: float = 10.0
    progress_handler_steps: int = 1000

    max_sql_length: int = 10_000
    max_ast_nodes: int = 400
    max_subquery_depth: int = 6
    max_expression_depth: int = 24
    max_joins: int = 8
    max_ctes: int = 5
    max_subqueries: int = 6
    max_limit: int = 1000
    max_select_columns: int = 100

    max_output_rows: int = 1000
    max_output_columns: int = 100
    max_concurrent_executions: int = 4
    concurrency_acquire_timeout_s: float = 5.0

    allow_recursive_ctes: bool = True
    allow_views: bool = False
    parameterize_literals: bool = True

    blocked_functions: frozenset[str] = frozenset({
        "load_extension",
        "readfile",
        "writefile",
        "edit",
        "fts3_tokenizer",
        "fts5_source_id",
        "zipfile",
        "zipfile_cds",
        "sqlar_compress",
        "sqlar_uncompress",
        "shell",
        "system",
        "sqlite_compileoption_get",
        "sqlite_compileoption_used",
    })


def get_execution_config() -> ExecutionSecurityConfig:
    """Build ExecutionSecurityConfig using conservative defaults and optional env overrides."""
    return ExecutionSecurityConfig(
        max_execution_time_s=_env_float("NL_TO_SQL_EXEC_TIMEOUT_S", 10.0, minimum=0.01),
        progress_handler_steps=_env_int("NL_TO_SQL_PROGRESS_STEPS", 1000, minimum=1),
        max_sql_length=_env_int("NL_TO_SQL_MAX_SQL_LENGTH", 10_000, minimum=32),
        max_ast_nodes=_env_int("NL_TO_SQL_MAX_AST_NODES", 400, minimum=10),
        max_subquery_depth=_env_int("NL_TO_SQL_MAX_SUBQUERY_DEPTH", 6, minimum=1),
        max_expression_depth=_env_int("NL_TO_SQL_MAX_EXPR_DEPTH", 24, minimum=4),
        max_joins=_env_int("NL_TO_SQL_MAX_JOINS", 8, minimum=0),
        max_ctes=_env_int("NL_TO_SQL_MAX_CTES", 5, minimum=0),
        max_subqueries=_env_int("NL_TO_SQL_MAX_SUBQUERIES", 6, minimum=0),
        max_limit=_env_int("NL_TO_SQL_MAX_LIMIT", 1000, minimum=1),
        max_select_columns=_env_int("NL_TO_SQL_MAX_SELECT_COLS", 100, minimum=1),
        max_output_rows=_env_int("NL_TO_SQL_MAX_OUTPUT_ROWS", 1000, minimum=1),
        max_output_columns=_env_int("NL_TO_SQL_MAX_OUTPUT_COLS", 100, minimum=1),
        max_concurrent_executions=_env_int("NL_TO_SQL_MAX_CONCURRENT_EXECS", 4, minimum=1),
        concurrency_acquire_timeout_s=_env_float("NL_TO_SQL_CONCURRENCY_WAIT_S", 5.0, minimum=0.01),
        allow_recursive_ctes=_env_bool("NL_TO_SQL_ALLOW_RECURSIVE_CTES", True),
        allow_views=_env_bool("NL_TO_SQL_ALLOW_VIEWS", False),
        parameterize_literals=_env_bool("NL_TO_SQL_PARAMETERIZE_LITERALS", True),
    )
