from __future__ import annotations

from typing import Any


class AnswerGenerator:
    """Produce a deterministic natural-language summary from verified results."""

    def generate(self, question: str, execution_result: dict[str, Any],
                 verification: dict[str, Any] | None = None, language: str = "en") -> dict[str, Any]:
        verification = verification or {}
        if not execution_result or not execution_result.get("success"):
            message = "The query could not be executed safely."
            return {"success": False, "answer": message, "language": language}
        if verification.get("verified") is False:
            message = "The query ran, but its result did not pass verification. The result is not presented as a confirmed answer."
            return {"success": False, "answer": message, "language": language,
                    "verification_status": verification.get("status")}

        rows = execution_result.get("rows", [])
        columns = execution_result.get("columns", [])
        count = execution_result.get("row_count", len(rows))
        if not rows:
            answer = "No matching records were found."
        elif len(columns) == 1 and len(rows) == 1:
            value = rows[0].get(columns[0])
            answer = f"{columns[0]}: {value}."
        else:
            answer = f"Found {count} result row(s) with {len(columns)} column(s)."
        if execution_result.get("truncated"):
            answer += f" Results are limited to the first {execution_result.get('row_limit')} rows."
        if verification.get("status") == "integrity_checked_semantics_unproven":
            answer += " Result integrity was checked; semantic correctness has not been independently proven."
        return {"success": True, "answer": answer, "language": language,
                "columns": columns, "rows": rows, "row_count": count,
                "verification_status": verification.get("status", "not_checked")}
