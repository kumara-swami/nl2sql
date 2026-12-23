from __future__ import annotations

from typing import Any, Callable


class SQLCorrector:
    """Conservative, bounded repair loop for SQL validation failures.

    A repair is never considered successful until it passes the full validation
    gate. The original candidate and validation trace are retained in the result.
    """

    def __init__(self, llm_client: Any, max_attempts: int = 1, validator_factory: Callable | None = None,
                 max_new_tokens: int = 256):
        self.llm_client = llm_client
        self.max_attempts = max(0, min(int(max_attempts), 2))
        self.validator_factory = validator_factory
        self.max_new_tokens = max(128, int(max_new_tokens))

    def _gate(self, schema: dict[str, Any]):
        from .sql_validation_gate import SQLValidationGate
        return SQLValidationGate(schema, self.validator_factory)

    @staticmethod
    def _repair_prompt(question: str, plan: dict[str, Any], schema: dict[str, Any],
                       candidate: str, failure: dict[str, Any]) -> str:
        import json
        return """Repair the SQLite SQL candidate using the validation error.
Return exactly one read-only SELECT statement and nothing else.
Do not change the user's requested meaning. Preserve valid filters, joins,
aggregations and ordering. Use only exact identifiers in the schema. Do not
invent join keys. If the error reveals ambiguity that cannot be resolved from
provided information, return NEEDS_CLARIFICATION and do not guess.

QUESTION:\n""" + question + "\n\nPLAN:\n" + json.dumps(plan, ensure_ascii=False, default=str) + "\n\nSCHEMA:\n" + json.dumps(schema, ensure_ascii=False, default=str) + "\n\nINVALID SQL:\n" + candidate + "\n\nVALIDATION FAILURE:\n" + json.dumps(failure, ensure_ascii=False, default=str)

    def correct(self, question: str, plan: dict[str, Any], schema: dict[str, Any], sql: str) -> dict[str, Any]:
        gate = self._gate(schema)
        first = gate.validate(sql)
        trace = [{"attempt": 0, "sql": sql, "validation": first}]
        if first["valid"]:
            return {"valid": True, "sql": first["sql"], "original_sql": sql, "attempts": 0, "trace": trace}

        candidate = sql
        for attempt in range(1, self.max_attempts + 1):
            prompt = self._repair_prompt(question, plan, schema, candidate, trace[-1]["validation"])
            candidate = self.llm_client.generate_sql(prompt, max_new_tokens=self.max_new_tokens)
            if not isinstance(candidate, str) or not candidate.strip() or "NEEDS_CLARIFICATION" in candidate.upper():
                failure = {"valid": False, "stage": "repair", "error": "Model could not safely repair the query."}
                trace.append({"attempt": attempt, "sql": candidate, "validation": failure})
                break
            candidate = candidate.strip()
            checked = gate.validate(candidate)
            trace.append({"attempt": attempt, "sql": candidate, "validation": checked})
            if checked["valid"]:
                return {"valid": True, "sql": checked["sql"], "original_sql": sql, "attempts": attempt, "trace": trace}
        return {"valid": False, "sql": None, "original_sql": sql, "attempts": len(trace) - 1, "trace": trace,
                "error": "SQL did not pass validation after the permitted repair attempts."}
