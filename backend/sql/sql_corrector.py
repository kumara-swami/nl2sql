from __future__ import annotations

import json
from typing import Any, Callable


class SQLCorrector:
    """Conservative, bounded repair loop for SQL validation failures.

    A repair is never considered successful until it passes the full validation
    gate. The original candidate and validation trace are retained in the result.
    """

    def __init__(
        self,
        llm_client: Any,
        max_attempts: int = 1,
        validator_factory: Callable | None = None,
        max_new_tokens: int = 256,
        gate: Any | None = None,
        normalizer: Callable[[str], str] | None = None,
        correction_prompt_builder: Callable[[str, str, list[str]], str] | None = None,
    ):
        self.llm_client = llm_client
        self.max_attempts = max(0, min(int(max_attempts), 2))
        self.validator_factory = validator_factory
        self.max_new_tokens = max(128, int(max_new_tokens))
        self.gate = gate
        self.normalizer = normalizer
        self.correction_prompt_builder = correction_prompt_builder

    def _gate(self, schema: dict[str, Any]):
        if self.gate is not None:
            return self.gate
        from sql.sql_validation_gate import SQLValidationGate
        return SQLValidationGate(schema, self.validator_factory)

    @staticmethod
    def _repair_prompt(
        question: str,
        plan: dict[str, Any],
        schema: dict[str, Any],
        candidate: str,
        failure: dict[str, Any],
    ) -> str:
        return (
            "Repair the SQLite SQL candidate using the validation error.\n"
            "Return exactly one read-only SELECT statement and nothing else.\n"
            "Do not change the user's requested meaning. Preserve valid filters, joins,\n"
            "aggregations and ordering. Use only exact identifiers in the schema. Do not\n"
            "invent join keys. If the error reveals ambiguity that cannot be resolved from\n"
            "provided information, return NEEDS_CLARIFICATION and do not guess.\n\n"
            "QUESTION:\n" + question
            + "\n\nPLAN:\n" + json.dumps(plan, ensure_ascii=False, default=str)
            + "\n\nSCHEMA:\n" + json.dumps(schema, ensure_ascii=False, default=str)
            + "\n\nINVALID SQL:\n" + candidate
            + "\n\nVALIDATION FAILURE:\n" + json.dumps(failure, ensure_ascii=False, default=str)
        )

    def correct(
        self,
        question: str,
        plan: dict[str, Any],
        schema: dict[str, Any],
        sql: str,
        semantic_hints: list[dict[str, Any]] | None = None,
        original_prompt: str | None = None,
    ) -> dict[str, Any]:
        gate = self._gate(schema)
        first = gate.validate(sql, semantic_hints=semantic_hints)
        trace = [{"attempt": 0, "sql": sql, "validation": first}]
        if first["valid"]:
            return {
                "valid": True,
                "sql": sql.strip(),
                "normalized_parsed_sql": first.get("sql"),
                "original_sql": sql,
                "last_sql": sql.strip(),
                "attempts": 0,
                "trace": trace,
                "validation": first,
                "needs_clarification": False,
            }

        candidate = sql
        last_validation = first
        needs_clarification = False

        for attempt in range(1, self.max_attempts + 1):
            errors = last_validation.get("errors") or (
                [last_validation["error"]] if last_validation.get("error") else []
            )
            if self.correction_prompt_builder is not None and original_prompt is not None:
                prompt = self.correction_prompt_builder(
                    original_prompt,
                    candidate,
                    errors,
                )
            else:
                prompt = self._repair_prompt(
                    question,
                    plan,
                    schema,
                    candidate,
                    last_validation,
                )

            repaired = self.llm_client.generate_sql(prompt, max_new_tokens=self.max_new_tokens)
            if not isinstance(repaired, str) or not repaired.strip() or "NEEDS_CLARIFICATION" in repaired.upper():
                needs_clarification = isinstance(repaired, str) and "NEEDS_CLARIFICATION" in repaired.upper()
                failure = {
                    "valid": False,
                    "stage": "repair",
                    "error": "Model could not safely repair the query.",
                    "errors": ["Model could not safely repair the query."],
                    "validations": last_validation.get("validations", {}),
                }
                trace.append({"attempt": attempt, "sql": repaired, "validation": failure})
                last_validation = failure
                break

            candidate = repaired.strip()
            if self.normalizer is not None:
                candidate = self.normalizer(candidate)

            checked = gate.validate(candidate, semantic_hints=semantic_hints)
            trace.append({"attempt": attempt, "sql": candidate, "validation": checked})
            last_validation = checked

            if checked["valid"]:
                return {
                    "valid": True,
                    "sql": candidate,
                    "normalized_parsed_sql": checked.get("sql"),
                    "original_sql": sql,
                    "last_sql": candidate,
                    "attempts": attempt,
                    "trace": trace,
                    "validation": checked,
                    "needs_clarification": False,
                }

        return {
            "valid": False,
            "sql": None,
            "original_sql": sql,
            "last_sql": candidate,
            "attempts": len(trace) - 1,
            "trace": trace,
            "validation": last_validation,
            "needs_clarification": needs_clarification,
            "error": "SQL did not pass validation after the permitted repair attempts.",
        }
