from __future__ import annotations

import json
from typing import Any, Protocol


class SQLClient(Protocol):
    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str: ...


class SQLGenerator:
    """Generate a read-only SQL candidate from an explicit query plan.

    This component deliberately does not claim that generated SQL is correct.
    Its output must pass SQLValidator and execution/result checks downstream.
    """

    def __init__(self, llm_client: SQLClient, max_new_tokens: int = 256):
        self.llm_client = llm_client
        self.max_new_tokens = max(128, int(max_new_tokens))

    @staticmethod
    def build_prompt(question: str, plan: dict[str, Any], schema: dict[str, Any]) -> str:
        if not isinstance(plan, dict):
            raise TypeError("plan must be a dictionary")
        if not isinstance(schema, dict):
            raise TypeError("schema must be a dictionary")
        return (
            "Create one SQLite SELECT query for the user's request.\n\n"
            "NON-NEGOTIABLE RULES:\n"
            "- Output SQL only; no markdown, prose, or comments.\n"
            "- Exactly one read-only SELECT statement (WITH ... SELECT is allowed).\n"
            "- Use only physical table and column names present in the schema below.\n"
            "- Preserve exact identifiers, including spaces, punctuation, and trailing spaces; "
            "quote unusual identifiers with double quotes.\n"
            "- Never invent a column, table, filter value, or relationship.\n"
            "- Use a JOIN only when its key is supported by the supplied relationship metadata "
            "or an explicit relationship in the request.\n"
            "- Select only the fields requested by the user; do not use SELECT * unless the user "
            "explicitly requests all columns/records.\n"
            "- Preserve every requested filter, grouping, aggregation, ordering, and limit.\n"
            "- If the plan contains warnings about ambiguous tables, columns, or joins, "
            "return no SQL and state NEEDS_CLARIFICATION.\n\n"
            "USER QUESTION:\n"
            + question.strip()
            + "\n\nSTRUCTURED QUERY PLAN (JSON):\n"
            + json.dumps(plan, ensure_ascii=False, default=str)
            + "\n\nDATABASE SCHEMA (JSON):\n"
            + json.dumps(schema, ensure_ascii=False, default=str)
        )

    def generate(
        self,
        question: str,
        plan: dict[str, Any],
        schema: dict[str, Any],
        prompt: str | None = None,
    ) -> str:
        if not question or not question.strip():
            raise ValueError("question cannot be empty")
        if plan.get("needs_clarification"):
            raise ValueError("Query plan requires clarification; SQL generation was stopped.")

        active_prompt = prompt if prompt and prompt.strip() else self.build_prompt(question, plan, schema)
        sql = self.llm_client.generate_sql(active_prompt, max_new_tokens=self.max_new_tokens)
        if not isinstance(sql, str) or not sql.strip():
            raise RuntimeError("The SQL model returned an empty response.")
        if "NEEDS_CLARIFICATION" in sql.upper():
            raise ValueError("The SQL model identified an unresolved ambiguity.")
        return sql.strip()
