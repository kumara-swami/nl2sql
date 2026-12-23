from __future__ import annotations

from typing import Any, Callable


class SQLValidationGate:
    """Defense-in-depth gate: parse, schema-check, then enforce SELECT-only."""

    def __init__(self, schema: dict[str, Any], validator_factory: Callable | None = None):
        self.schema = schema or {}
        self.validator_factory = validator_factory

    def validate(self, sql: str) -> dict[str, Any]:
        if not isinstance(sql, str) or not sql.strip():
            return {"valid": False, "stage": "input", "error": "SQL is empty."}
        try:
            if self.validator_factory:
                validator = self.validator_factory(sql, self.schema)
            else:
                from sql_validator import SQLValidator
                validator = SQLValidator(sql, self.schema)
            syntax = validator.validate()
            if not syntax.get("valid"):
                return {"valid": False, "stage": "syntax", "error": syntax.get("error"), "details": syntax}
            readonly = validator.is_read_only()
            if not readonly:
                return {"valid": False, "stage": "read_only", "error": "Only one read-only SELECT statement is permitted."}
            schema_result = validator.validate_schema()
            if not schema_result.get("valid"):
                return {"valid": False, "stage": "schema", "error": schema_result.get("error"), "details": schema_result}
            return {"valid": True, "stage": "complete", "error": None, "sql": syntax.get("parsed") or sql.strip(), "details": schema_result}
        except ImportError as exc:
            return {"valid": False, "stage": "configuration", "error": f"SQL validation dependency unavailable: {exc}"}
        except Exception as exc:
            return {"valid": False, "stage": "validator", "error": str(exc)}
