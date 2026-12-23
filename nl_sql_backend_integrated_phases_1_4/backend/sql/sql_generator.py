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
        return """Create one SQLite SELECT query for the user's request.

NON-NEGOTIABLE RULES:
- Output SQL only; no markdown, prose, or comments.
- Exactly one read-only SELECT statement (WITH ... SELECT is allowed).
- Use only physical table and column names present in the schema below.
- Preserve exact identifiers, including spaces, punctuation, and trailing spaces; quote unusual identifiers with double quotes.
- Never invent a column, table, filter value, or relationship.
- Use a JOIN only when its key is supported by the supplied relationship metadata or an explicit relationship in the request.
- Select only the fields requested by the user; do not use SELECT * unless the user explicitly requests all columns/records.
- Preserve every requested filter, grouping, aggregation, ordering, and limit.
- If the plan contains warnings about ambiguous tables, columns, or joins, return no SQL and state NEEDS_CLARIFICATION.

USER QUESTION:
""" + question.strip() + "\n\nSTRUCTURED QUERY PLAN (JSON):\n" + json.dumps(plan, ensure_ascii=False, default=str) + "\n\nDATABASE SCHEMA (JSON):\n" + json.dumps(schema, ensure_ascii=False, default=str)

    def generate_from_prompt(self, prompt: str) -> str:
        """Generate SQL from the existing application's fully contextualized prompt."""
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt cannot be empty")
        sql = self.llm_client.generate_sql(prompt, max_new_tokens=self.max_new_tokens)
        if not isinstance(sql, str) or not sql.strip():
            raise RuntimeError("The SQL model returned an empty response.")
        if "NEEDS_CLARIFICATION" in sql.upper():
            raise ValueError("The SQL model identified an unresolved ambiguity.")
        return sql.strip()

    def generate(self, question: str, plan: dict[str, Any], schema: dict[str, Any]) -> str:
        if not question or not question.strip():
            raise ValueError("question cannot be empty")
        if plan.get("needs_clarification"):
            raise ValueError("Query plan requires clarification; SQL generation was stopped.")
        prompt = self.build_prompt(question, plan, schema)
        return self.generate_from_prompt(prompt)
