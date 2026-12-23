from __future__ import annotations

from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

from sqlglot import exp

from sql.execution_config import ExecutionSecurityConfig, get_execution_config
from sql.sql_parameterizer import parameterize_sql_literals
from sql.sql_validator import SQLValidator
from storage.paths import validate_workspace_database_path


_SEM_LOCK = threading.Lock()
_SEM_CAP: int | None = None
_EXECUTION_SEMAPHORE: threading.BoundedSemaphore | None = None


def get_execution_semaphore(limit: int | None = None) -> threading.BoundedSemaphore:
    """Return process-wide bounded semaphore for concurrent SQL executions."""
    global _SEM_CAP, _EXECUTION_SEMAPHORE
    cap = max(1, int(limit if limit is not None else get_execution_config().max_concurrent_executions))
    with _SEM_LOCK:
        if _EXECUTION_SEMAPHORE is None or _SEM_CAP != cap:
            _SEM_CAP = cap
            _EXECUTION_SEMAPHORE = threading.BoundedSemaphore(cap)
        return _EXECUTION_SEMAPHORE


class QueryExecutor:
    """
    Hardened single-statement read-only SQLite executor (Phase 5).

    Defense-in-depth layers enforced at execution time:
      1. Trusted database path validation (suffix, non-traversal, optional root containment).
      2. Optional concurrency semaphore limit.
      3. Pre-execution AST & complexity checks (can be exercised alongside SQLValidationGate).
      4. Read-only SQLite URI connection (``mode=ro``) without file creation.
      5. Extension loading disabled + ``PRAGMA query_only = ON``.
      6. Strict allow/deny SQLite authorizer (SELECT/READ allowlist, blocked functions & views).
      7. Monotonic deadline ``set_progress_handler`` execution timeout + deterministic cleanup.
      8. AST predicate literal parameterization and incremental ``fetchmany`` row/column caps.
    """

    def __init__(
        self,
        database_path: str | Path,
        max_rows: int | None = None,
        max_columns: int | None = None,
        timeout: float | None = None,
        allowed_tables: set[str] | list[str] | None = None,
        workspace_id: str | None = None,
        enforce_path_containment: bool = False,
        allowed_roots: list[str | Path] | None = None,
        allowed_exact_paths: list[str | Path] | None = None,
        config: ExecutionSecurityConfig | None = None,
        execution_semaphore: threading.BoundedSemaphore | None = None,
    ):
        self.config = config or get_execution_config()
        self.database_path = str(database_path)
        self.max_rows = max(1, int(max_rows if max_rows is not None else self.config.max_output_rows))
        self.max_columns = max(1, int(max_columns if max_columns is not None else self.config.max_output_columns))
        self.timeout = max(0.01, float(timeout if timeout is not None else self.config.max_execution_time_s))
        self.allowed_tables = (
            {str(t).strip().casefold() for t in allowed_tables if str(t).strip()}
            if allowed_tables is not None
            else None
        )
        self.workspace_id = workspace_id
        self.enforce_path_containment = bool(enforce_path_containment)
        self.allowed_roots = allowed_roots
        self.allowed_exact_paths = allowed_exact_paths
        self.execution_semaphore = execution_semaphore

    def _build_authorizer(
        self,
        views: set[str] | None = None,
        cte_names: set[str] | None = None,
        state: dict[str, Any] | None = None,
    ):
        blocked_fns = self.config.blocked_functions
        allowed_tables = self.allowed_tables
        allow_views = self.config.allow_views
        allow_recursive = self.config.allow_recursive_ctes
        known_views = {v.casefold() for v in (views or set())}
        known_ctes = {c.casefold() for c in (cte_names or set())}
        auth_state = state if state is not None else {}

        act_select = getattr(sqlite3, "SQLITE_SELECT", 21)
        act_read = getattr(sqlite3, "SQLITE_READ", 20)
        act_function = getattr(sqlite3, "SQLITE_FUNCTION", 31)
        act_recursive = getattr(sqlite3, "SQLITE_RECURSIVE", None)

        def authorize(action, arg1, arg2, database, trigger):
            if action == act_select:
                return sqlite3.SQLITE_OK

            if act_recursive is not None and action == act_recursive:
                if allow_recursive:
                    return sqlite3.SQLITE_OK
                auth_state["denied_reason"] = "Recursive CTEs are disabled by policy."
                auth_state["denied_type"] = "resource_limit_exceeded"
                return sqlite3.SQLITE_DENY

            if action == act_read:
                tbl = str(arg1 or "").strip()
                tbl_low = tbl.casefold()
                if not tbl or tbl_low.startswith("sqlite_"):
                    auth_state["denied_reason"] = "Access to internal SQLite tables is denied."
                    auth_state["denied_type"] = "internal_table_access"
                    return sqlite3.SQLITE_DENY
                if database is None and allow_recursive and tbl_low in known_ctes:
                    return sqlite3.SQLITE_OK
                if database and str(database).casefold() != "main":
                    auth_state["denied_reason"] = "Access to non-main SQLite databases is denied."
                    auth_state["denied_type"] = "unauthorized_table"
                    return sqlite3.SQLITE_DENY
                if not allow_views and tbl_low in known_views:
                    auth_state["denied_reason"] = f"Access to SQLite view '{tbl}' is not permitted."
                    auth_state["denied_type"] = "unauthorized_table"
                    return sqlite3.SQLITE_DENY
                if allowed_tables is not None and tbl_low not in allowed_tables:
                    auth_state["denied_reason"] = f"Table '{tbl}' is not authorized in the active workspace."
                    auth_state["denied_type"] = "unauthorized_table"
                    return sqlite3.SQLITE_DENY
                auth_state["decision"] = "allow"
                return sqlite3.SQLITE_OK

            if action == act_function:
                fn_name = str(arg2 or "").strip().casefold()
                if fn_name in blocked_fns:
                    auth_state["denied_reason"] = f"SQL function '{fn_name}' is blocked."
                    auth_state["denied_type"] = "unsafe_function"
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            # Explicit allowlist only: deny all writes, DDL, ATTACH, DETACH, PRAGMA, transactions
            auth_state["denied_reason"] = "Operation denied by read-only SQLite authorizer."
            auth_state["denied_type"] = "read_only_violation"
            return sqlite3.SQLITE_DENY

        return authorize

    def _validate_database_target(self) -> tuple[Path | None, dict[str, Any] | None]:
        raw = str(self.database_path or "").strip()
        if not raw or "\x00" in raw:
            return None, self._error("Invalid database target.", error_type="unauthorized_workspace")
        if ".." in Path(raw).parts:
            return None, self._error("Database path traversal is not permitted.", error_type="unauthorized_workspace")

        if self.enforce_path_containment:
            try:
                resolved = validate_workspace_database_path(
                    raw,
                    allowed_roots=self.allowed_roots,
                    allowed_exact_paths=self.allowed_exact_paths,
                    must_exist=True,
                )
                return resolved, None
            except ValueError:
                return None, self._error(
                    "Workspace database target failed authorization or availability checks.",
                    error_type="unauthorized_workspace",
                )

        resolved = Path(raw).resolve()
        if resolved.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}:
            return None, self._error("Unsupported database file type.", error_type="unauthorized_workspace")
        if not resolved.exists() or not resolved.is_file():
            return None, self._error("Workspace database file is unavailable.", error_type="database_unavailable")
        return resolved, None

    def execute(
        self,
        sql: str,
        *,
        enforce_ast: bool = True,
        parameterize: bool | None = None,
    ) -> dict[str, Any]:
        if not isinstance(sql, str) or not sql.strip():
            return self._error("SQL query cannot be empty.", error_type="sql_parse_error")

        db_path, path_err = self._validate_database_target()
        if path_err is not None or db_path is None:
            return path_err  # type: ignore[return-value]

        cte_names: set[str] = set()
        try:
            ast_helper = SQLValidator(sql, schema={}, config=self.config)
            parsed_ast = ast_helper._parse_single_statement()
            cte_names = {
                c.alias_or_name.casefold()
                for c in parsed_ast.find_all(exp.CTE)
                if c.alias_or_name
            }
        except Exception:
            parsed_ast = None
            cte_names = set()

        if enforce_ast:
            ast_schema = (
                {tbl: {"columns": []} for tbl in self.allowed_tables}
                if self.allowed_tables is not None
                else {}
            )
            validator = SQLValidator(sql, schema=ast_schema, config=self.config)
            ro = validator.validate_read_only()
            if not ro.get("valid"):
                return self._error(
                    str(ro.get("error") or "Only read-only SELECT statements are permitted."),
                    error_type=str(ro.get("error_type") or "read_only_violation"),
                )
            cx = validator.validate_complexity()
            if not cx.get("valid"):
                return self._error(
                    str(cx.get("error") or "SQL complexity limits exceeded."),
                    error_type=str(cx.get("error_type") or "resource_limit_exceeded"),
                )
            if self.allowed_tables is not None:
                # Case-insensitive table verification before opening SQLite
                try:
                    parsed = parsed_ast if parsed_ast is not None else validator._parse_single_statement()
                    _, _, unmapped = validator._get_table_aliases(parsed)
                except Exception:
                    unmapped = []
                for tbl in unmapped:
                    tlow = str(tbl).casefold()
                    if tlow.startswith("sqlite_"):
                        return self._error(
                            "Access to internal SQLite metadata tables is not permitted.",
                            error_type="internal_table_access",
                        )
                    if tlow not in cte_names and tlow not in self.allowed_tables:
                        return self._error(
                            f"Table '{tbl}' is not authorized in the active workspace.",
                            error_type="unauthorized_table",
                        )

        use_params = self.config.parameterize_literals if parameterize is None else bool(parameterize)
        exec_sql = sql
        exec_params: dict[str, Any] = {}
        if use_params:
            exec_sql, exec_params = parameterize_sql_literals(sql)

        semaphore = self.execution_semaphore
        acquired = False
        if semaphore is not None:
            acquired = semaphore.acquire(timeout=self.config.concurrency_acquire_timeout_s)
            if not acquired:
                return self._error(
                    "Database execution capacity is currently busy. Please retry shortly.",
                    error_type="concurrency_limit_exceeded",
                )

        connection: sqlite3.Connection | None = None
        cursor: sqlite3.Cursor | None = None
        timed_out = {"flag": False}
        auth_state: dict[str, Any] = {"decision": "none", "denied_reason": None, "denied_type": None}
        t0 = time.perf_counter()

        try:
            ro_uri = db_path.as_uri() + "?mode=ro"
            connection = sqlite3.connect(ro_uri, uri=True, timeout=min(self.timeout, 5.0))
            connection.row_factory = sqlite3.Row

            if hasattr(connection, "enable_load_extension"):
                try:
                    connection.enable_load_extension(False)
                except sqlite3.Error:
                    pass

            connection.execute("PRAGMA query_only = ON;")

            views: set[str] = set()
            if not self.config.allow_views:
                try:
                    v_rows = connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'view'"
                    ).fetchall()
                    views = {str(r[0]).casefold() for r in v_rows if r and r[0]}
                except sqlite3.Error:
                    views = set()

            connection.set_authorizer(
                self._build_authorizer(views=views, cte_names=cte_names, state=auth_state)
            )

            deadline = time.monotonic() + self.timeout

            def _progress_handler() -> int:
                if time.monotonic() >= deadline:
                    timed_out["flag"] = True
                    return 1
                return 0

            connection.set_progress_handler(_progress_handler, self.config.progress_handler_steps)

            cursor = connection.execute(exec_sql, exec_params)
            if cursor.description is None:
                return self._error(
                    "Only read-only queries that return rows are permitted.",
                    error_type="read_only_violation",
                )

            columns = [item[0] for item in cursor.description]
            if len(columns) > self.max_columns:
                return self._error(
                    f"Query returned {len(columns)} columns, exceeding maximum allowed {self.max_columns}.",
                    error_type="resource_limit_exceeded",
                )

            fetched = cursor.fetchmany(self.max_rows + 1)
            truncated = len(fetched) > self.max_rows
            fetched = fetched[:self.max_rows]
            rows = [dict(row) for row in fetched]
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)

            return {
                "success": True,
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "column_count": len(columns),
                "truncated": truncated,
                "row_limit": self.max_rows,
                "column_limit": self.max_columns,
                "execution_time_ms": elapsed_ms,
                "parameterized": bool(exec_params),
                "authorizer_decision": auth_state.get("decision", "allow"),
                "read_only_mode": True,
            }

        except sqlite3.Error as exc:
            if timed_out["flag"]:
                return self._error(
                    "The query exceeded the configured execution time limit.",
                    error_type="execution_timeout",
                    execution_time_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                )
            if auth_state.get("denied_type"):
                return self._error(
                    str(auth_state.get("denied_reason") or "Query denied by SQLite security policy."),
                    error_type=str(auth_state["denied_type"]),
                    authorizer_decision="deny",
                )
            msg = str(exc)
            low = msg.casefold()
            if "readonly database" in low or "not authorized" in low:
                return self._error("Only read-only operations are permitted.", error_type="read_only_violation")
            if "malformed" in low or "not a database" in low or "unable to open" in low:
                return self._error("Database file is unavailable or corrupted.", error_type="database_unavailable")
            return self._error(msg, error_type="sqlite_execution_error")

        finally:
            if connection is not None:
                try:
                    connection.set_progress_handler(None, 0)
                except sqlite3.Error:
                    pass
                try:
                    connection.set_authorizer(None)
                except sqlite3.Error:
                    pass
            if cursor is not None:
                try:
                    cursor.close()
                except sqlite3.Error:
                    pass
            if connection is not None:
                try:
                    connection.close()
                except sqlite3.Error:
                    pass
            if acquired and semaphore is not None:
                semaphore.release()

    @staticmethod
    def _error(
        message: str,
        *,
        error_type: str = "sqlite_execution_error",
        execution_time_ms: float | None = None,
        authorizer_decision: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "success": False,
            "columns": [],
            "rows": [],
            "row_count": 0,
            "column_count": 0,
            "truncated": False,
            "error": message,
            "error_type": error_type,
            "stage": "database_execution",
        }
        if execution_time_ms is not None:
            payload["execution_time_ms"] = execution_time_ms
        if authorizer_decision is not None:
            payload["authorizer_decision"] = authorizer_decision
        return payload
