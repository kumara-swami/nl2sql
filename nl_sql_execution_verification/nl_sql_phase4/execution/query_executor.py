from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


class QueryExecutor:
    """Execute exactly one read-only SQLite statement with bounded results.

    SQLite's authorizer is the final enforcement layer; SQL text inspection alone
    is not relied upon to prevent writes, schema changes, ATTACH, or PRAGMA.
    """

    _DENIED_ACTION_NAMES = (
        "SQLITE_INSERT", "SQLITE_UPDATE", "SQLITE_DELETE", "SQLITE_CREATE_INDEX",
        "SQLITE_CREATE_TABLE", "SQLITE_CREATE_TEMP_INDEX", "SQLITE_CREATE_TEMP_TABLE",
        "SQLITE_CREATE_TEMP_TRIGGER", "SQLITE_CREATE_TEMP_VIEW", "SQLITE_CREATE_TRIGGER",
        "SQLITE_CREATE_VIEW", "SQLITE_DROP_INDEX", "SQLITE_DROP_TABLE",
        "SQLITE_DROP_TEMP_INDEX", "SQLITE_DROP_TEMP_TABLE", "SQLITE_DROP_TEMP_TRIGGER",
        "SQLITE_DROP_TEMP_VIEW", "SQLITE_DROP_TRIGGER", "SQLITE_DROP_VIEW",
        "SQLITE_ALTER_TABLE", "SQLITE_REINDEX", "SQLITE_ANALYZE", "SQLITE_ATTACH",
        "SQLITE_DETACH", "SQLITE_PRAGMA",
    )

    def __init__(self, database_path: str | Path, max_rows: int = 1000, timeout: float = 10.0):
        self.database_path = str(database_path)
        self.max_rows = max(1, int(max_rows))
        self.timeout = max(0.1, float(timeout))

    @staticmethod
    def _authorizer(denied: set[int]):
        def authorize(action, arg1, arg2, database, trigger):
            return sqlite3.SQLITE_DENY if action in denied else sqlite3.SQLITE_OK
        return authorize

    def execute(self, sql: str) -> dict[str, Any]:
        if not isinstance(sql, str) or not sql.strip():
            return self._error("SQL query cannot be empty.")
        connection = None
        try:
            connection = sqlite3.connect(self.database_path, timeout=self.timeout)
            connection.row_factory = sqlite3.Row
            denied = {getattr(sqlite3, name) for name in self._DENIED_ACTION_NAMES if hasattr(sqlite3, name)}
            connection.set_authorizer(self._authorizer(denied))
            cursor = connection.execute(sql)  # rejects multiple statements
            if cursor.description is None:
                return self._error("Only read-only queries that return rows are permitted.")
            columns = [item[0] for item in cursor.description]
            fetched = cursor.fetchmany(self.max_rows + 1)
            truncated = len(fetched) > self.max_rows
            fetched = fetched[:self.max_rows]
            rows = [dict(row) for row in fetched]
            return {
                "success": True, "columns": columns, "rows": rows,
                "row_count": len(rows), "truncated": truncated,
                "row_limit": self.max_rows,
            }
        except sqlite3.Error as exc:
            return self._error(str(exc))
        finally:
            if connection is not None:
                connection.close()

    @staticmethod
    def _error(message: str) -> dict[str, Any]:
        return {"success": False, "columns": [], "rows": [], "row_count": 0,
                "truncated": False, "error": message}
