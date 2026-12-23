from __future__ import annotations

import re
from typing import Any

from .intent_classifier import IntentClassifier


class QuestionAnalyzer:
    """Resolve explicit schema mentions and query cues without inventing fields."""

    def __init__(self, schema: dict[str, Any]):
        self.schema = schema or {}
        self.classifier = IntentClassifier()
        self.tables = self._tables()

    def _tables(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for table, info in self.schema.items():
            if str(table).startswith("_") or not isinstance(info, dict):
                continue
            cols = info.get("columns", [])
            names = []
            if isinstance(cols, list):
                names = [str(c.get("name")) for c in cols if isinstance(c, dict) and c.get("name") is not None]
            found[str(table)] = names
        return found

    @staticmethod
    def _tokens(value: str) -> set[str]:
        return set(re.findall(r"[a-z0-9]+", value.casefold()))

    def _matches(self, phrase: str, text: str) -> bool:
        p = phrase.strip().casefold()
        t = text.casefold()
        if not p:
            return False
        # Exact phrase match first; normalized token match handles punctuation
        # and common underscore/space differences, but not partial substrings.
        if p in t:
            return True
        pt, tt = self._tokens(p), self._tokens(t)
        return bool(pt) and pt.issubset(tt)

    def analyze(self, question: str) -> dict[str, Any]:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("Question cannot be empty.")
        intent = self.classifier.classify(question)
        table_hits = [t for t in self.tables if self._matches(t.replace("_", " "), question)]
        column_hits = []
        for table, columns in self.tables.items():
            for col in columns:
                if self._matches(col, question):
                    column_hits.append({"table": table, "column": col})
        # Do not assume a requested output column merely because it exists.
        # Record exact schema mentions separately from unresolved projection.
        return {
            "original_question": question,
            "normalized_question": re.sub(r"\s+", " ", question).strip(),
            "intent": intent,
            "mentioned_tables": table_hits,
            "mentioned_columns": column_hits,
            "schema_tables": list(self.tables),
            "schema_column_count": sum(map(len, self.tables.values())),
            "projection_status": "explicit_mentions_found" if column_hits else "not_explicitly_resolved",
            "requires_llm_interpretation": not bool(column_hits),
            "warnings": ["No explicit schema column name was found; infer requested output fields cautiously and ask for clarification if ambiguous."] if not column_hits else [],
        }
