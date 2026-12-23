from __future__ import annotations

from typing import Any, Callable


class SQLValidationGate:
    """Defense-in-depth gate: syntax, read-only, schema, and optional semantic/intent checks."""

    def __init__(
        self,
        schema: dict[str, Any],
        validator_factory: Callable[[str, dict[str, Any]], Any] | None = None,
        extra_validators: dict[str, Callable[[str], dict[str, Any]]] | None = None,
        approved_relationships: list[dict[str, Any]] | None = None,
        query_plan: dict[str, Any] | None = None,
        resolved_context: dict[str, Any] | None = None,
    ):
        self.schema = schema or {}
        self.validator_factory = validator_factory
        self.extra_validators = extra_validators or {}
        self.approved_relationships = approved_relationships
        self.query_plan = query_plan
        self.resolved_context = resolved_context

    def _create_validator(self, sql: str):
        if self.validator_factory:
            return self.validator_factory(sql, self.schema)
        from sql.sql_validator import SQLValidator
        return SQLValidator(sql, self.schema)

    @staticmethod
    def _collect_errors(validations: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        for key, result in validations.items():
            if key == "read_only":
                if result is False:
                    errors.append("Generated SQL must be read-only.")
                continue
            if not isinstance(result, dict):
                continue
            error = result.get("error")
            if error:
                errors.append(error)
            violations = result.get("violations")
            if isinstance(violations, list):
                errors.extend(v for v in violations if v)
        return list(dict.fromkeys(errors))

    def validate(
        self,
        sql: str,
        semantic_hints: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(sql, str) or not sql.strip():
            empty_validations = {
                "syntax": {"valid": False, "error": "SQL is empty."},
                "schema": {"valid": False, "error": "SQL is empty."},
                "semantic": {"valid": True, "error": None, "violations": []},
                "read_only": False,
            }
            return {
                "valid": False,
                "stage": "input",
                "error": "SQL is empty.",
                "errors": ["SQL is empty."],
                "validations": empty_validations,
            }

        try:
            validator = self._create_validator(sql)

            syntax = validator.validate()
            if hasattr(validator, "validate_read_only"):
                ro_result = (
                    validator.validate_read_only()
                    if syntax.get("valid")
                    else {"valid": False, "error": syntax.get("error"), "error_type": "sql_parse_error"}
                )
                readonly = bool(ro_result.get("valid"))
            else:
                readonly = bool(validator.is_read_only()) if syntax.get("valid") else False
                ro_result = {"valid": readonly, "error": None if readonly else "Only one read-only SELECT statement is permitted."}

            if hasattr(validator, "validate_complexity"):
                complexity_result = (
                    validator.validate_complexity()
                    if syntax.get("valid") and readonly
                    else (
                        {"valid": False, "error": ro_result.get("error"), "violations": []}
                        if syntax.get("valid") and not readonly
                        else {"valid": False, "error": syntax.get("error"), "violations": []}
                    )
                )
            else:
                complexity_result = {"valid": True, "error": None, "violations": []}

            schema_result = (
                validator.validate_schema()
                if syntax.get("valid")
                else {"valid": False, "error": syntax.get("error")}
            )

            if hasattr(validator, "validate_relationships"):
                relationship_result = (
                    validator.validate_relationships(self.approved_relationships)
                    if syntax.get("valid")
                    else {"valid": False, "error": syntax.get("error"), "violations": []}
                )
            else:
                relationship_result = {"valid": True, "error": None, "violations": []}

            if semantic_hints and hasattr(validator, "validate_semantic_constraints"):
                semantic_result = (
                    validator.validate_semantic_constraints(semantic_hints)
                    if syntax.get("valid")
                    else {"valid": False, "error": syntax.get("error"), "violations": []}
                )
            else:
                semantic_result = {"valid": True, "error": None, "violations": []}

            if self.query_plan and isinstance(self.query_plan.get("query_ir"), dict):
                if syntax.get("valid"):
                    from sql.sql_consistency import SQLPlanConsistencyValidator
                    consistency_result = SQLPlanConsistencyValidator(
                        sql=sql,
                        query_plan=self.query_plan,
                        schema=self.schema,
                        resolved_context=self.resolved_context,
                    ).validate()
                else:
                    consistency_result = {"valid": False, "error": syntax.get("error"), "violations": []}
            else:
                consistency_result = {"valid": True, "error": None, "violations": []}

            validations: dict[str, Any] = {
                "syntax": syntax,
                "schema": schema_result,
                "relationship": relationship_result,
                "semantic": semantic_result,
                "consistency": consistency_result,
                "complexity": complexity_result,
                "read_only": readonly,
            }

            for name, check_fn in self.extra_validators.items():
                if syntax.get("valid"):
                    validations[name] = check_fn(sql)
                else:
                    validations[name] = {"valid": False, "error": syntax.get("error")}

            errors = self._collect_errors(validations)

            if not syntax.get("valid"):
                syn_err = str(syntax.get("error") or "")
                syn_err_type = (
                    "multiple_statements"
                    if "Multiple SQL statements" in syn_err
                    else (
                        "resource_limit_exceeded"
                        if "exceeds maximum allowed limit" in syn_err
                        else (
                            "read_only_violation"
                            if "Unsupported or non-SELECT SQL command" in syn_err
                            else "sql_parse_error"
                        )
                    )
                )
                return {
                    "valid": False,
                    "stage": "syntax",
                    "error_type": syn_err_type,
                    "error": syntax.get("error"),
                    "errors": errors,
                    "details": syntax,
                    "validations": validations,
                }

            if not readonly:
                return {
                    "valid": False,
                    "stage": "read_only",
                    "error_type": ro_result.get("error_type") or "read_only_violation",
                    "error": ro_result.get("error") or "Only one read-only SELECT statement is permitted.",
                    "errors": errors,
                    "details": ro_result,
                    "validations": validations,
                }

            if not complexity_result.get("valid", True):
                return {
                    "valid": False,
                    "stage": "complexity",
                    "error_type": complexity_result.get("error_type") or "resource_limit_exceeded",
                    "error": complexity_result.get("error"),
                    "errors": errors,
                    "details": complexity_result,
                    "validations": validations,
                }

            if not schema_result.get("valid"):
                return {
                    "valid": False,
                    "stage": "schema",
                    "error_type": schema_result.get("error_type") or "invalid_schema_reference",
                    "error": schema_result.get("error"),
                    "errors": errors,
                    "details": schema_result,
                    "validations": validations,
                }

            if not relationship_result.get("valid"):
                return {
                    "valid": False,
                    "stage": "relationship",
                    "error_type": "relationship_validation_failure",
                    "error": relationship_result.get("error"),
                    "errors": errors,
                    "details": relationship_result,
                    "validations": validations,
                }

            if not semantic_result.get("valid"):
                return {
                    "valid": False,
                    "stage": "semantic",
                    "error_type": "query_plan_inconsistency",
                    "error": semantic_result.get("error"),
                    "errors": errors,
                    "details": semantic_result,
                    "validations": validations,
                }

            if not consistency_result.get("valid"):
                return {
                    "valid": False,
                    "stage": "consistency",
                    "error_type": "query_plan_inconsistency",
                    "error": consistency_result.get("error"),
                    "errors": errors,
                    "details": consistency_result,
                    "validations": validations,
                }

            for name in self.extra_validators:
                result = validations[name]
                if not result.get("valid", False):
                    return {
                        "valid": False,
                        "stage": name,
                        "error": result.get("error"),
                        "errors": errors,
                        "details": result,
                        "validations": validations,
                    }

            return {
                "valid": True,
                "stage": "complete",
                "error": None,
                "errors": [],
                "sql": syntax.get("parsed") or sql.strip(),
                "details": schema_result,
                "validations": validations,
            }

        except ImportError as exc:
            return {
                "valid": False,
                "stage": "configuration",
                "error": f"SQL validation dependency unavailable: {exc}",
                "errors": [f"SQL validation dependency unavailable: {exc}"],
                "validations": {},
            }
        except Exception as exc:
            return {
                "valid": False,
                "stage": "validator",
                "error": str(exc),
                "errors": [str(exc)],
                "validations": {},
            }
