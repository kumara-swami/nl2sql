from __future__ import annotations

import re
from typing import Any

from .intent_classifier import IntentClassifier
from .semantic_linker import SemanticColumnLinker, tokenize_identifier

try:
    from ..language.multilingual_normalizer import MultilingualNormalizer
except ImportError:  # pragma: no cover - standalone fallback
    from language.multilingual_normalizer import MultilingualNormalizer  # type: ignore


class QuestionAnalyzer:
    """Resolve explicit and semantic schema mentions cleanly without inventing fields."""

    def __init__(
        self,
        schema: dict[str, Any],
        custom_synonyms: dict[str, str] | None = None,
        previous_language: str | None = None,
        custom_value_aliases: dict[str, list[str]] | None = None,
    ):
        self.schema = schema or {}
        self.classifier = IntentClassifier()
        self.custom_synonyms = custom_synonyms
        self.previous_language = previous_language
        self.custom_value_aliases = custom_value_aliases
        self.tables = self._tables()
        self.linker = SemanticColumnLinker(self.schema, custom_synonyms=custom_synonyms)
        self.normalizer = MultilingualNormalizer()

    def _tables(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}

        for table, info in self.schema.items():
            if str(table).startswith("_") or not isinstance(info, dict):
                continue

            cols = info.get("columns", [])
            names = []

            if isinstance(cols, list):
                names = [
                    str(c.get("name"))
                    for c in cols
                    if isinstance(c, dict) and c.get("name") is not None
                ]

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

        if p in t:
            return True

        aliases = {
            "no": "number",
            "num": "number",
        }

        phrase_tokens = [
            aliases.get(token, token)
            for token in re.findall(r"[a-z0-9]+", p)
        ]
        text_tokens = re.findall(r"[a-z0-9]+", t)

        size = len(phrase_tokens)
        if size == 0:
            return False

        return any(
            text_tokens[i : i + size] == phrase_tokens
            for i in range(len(text_tokens) - size + 1)
        )

    def _matches_table(self, table: str, question: str) -> bool:
        if self._matches(table.replace("_", " "), question):
            return True
        tbl_tokens = tokenize_identifier(table)
        q_tokens = set(tokenize_identifier(question))
        return bool(tbl_tokens) and set(tbl_tokens).issubset(q_tokens)

    def analyze(self, question: str) -> dict[str, Any]:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("Question cannot be empty.")

        norm = self.normalizer.normalize(
            question,
            schema=self.schema,
            previous_language=self.previous_language,
            custom_value_aliases=self.custom_value_aliases,
        )
        effective_question = norm.normalized_question or re.sub(r"\s+", " ", question).strip()

        intent = self.classifier.classify(effective_question)

        # Match longer multi-token table names first and mask literal occurrences
        # so e.g. 'order_items' does not spuriously mark 'orders' as mentioned.
        table_hits: list[str] = []
        masked_q_for_tables = effective_question
        for table in sorted(self.tables, key=lambda t: (-len(tokenize_identifier(t)), -len(t))):
            if self._matches_table(table, masked_q_for_tables):
                table_hits.append(table)
                masked_q_for_tables = re.sub(
                    rf"(?<![a-z0-9_]){re.escape(table)}(?![a-z0-9_])",
                    " ",
                    masked_q_for_tables,
                    flags=re.IGNORECASE,
                )
        table_hits = [t for t in self.tables if t in set(table_hits)]

        column_hits: list[dict[str, Any]] = []
        seen_cols: set[tuple[str, str]] = set()

        for table, columns in self.tables.items():
            for column in columns:
                if self._matches(column, effective_question):
                    key = (table, column)
                    if key not in seen_cols:
                        seen_cols.add(key)
                        column_hits.append({"table": table, "column": column})

        # Lightweight semantic column linking (aliases, tokens, word order, types)
        link_result = self.linker.link(
            effective_question,
            intent=intent,
            mentioned_tables=table_hits,
        )
        for sel in link_result.get("selected_columns", []):
            key = (sel["table"], sel["column"])
            if key not in seen_cols:
                seen_cols.add(key)
                column_hits.append({
                    "table": sel["table"],
                    "column": sel["column"],
                    "match_method": sel.get("match_method"),
                    "confidence": sel.get("confidence"),
                })

        ambiguous_links = link_result.get("ambiguous_links", [])

        # When SemanticColumnLinker deterministically disambiguated a column to one table
        # (via explicit table context or covering-table evidence) without flagging ambiguity,
        # remove stale unlinked literal duplicate column hits from unmentioned tables.
        ambig_col_norms: set[str] = set()
        for a in ambiguous_links:
            for cand in ([{
                "table": a.get("candidate_table"),
                "column": a.get("candidate_column"),
            }] + list(a.get("alternative_candidates") or [])):
                cname = str(cand.get("column") or "").casefold()
                if cname:
                    ambig_col_norms.add(cname)

        unique_selected_by_col: dict[str, set[str]] = {}
        for sel in link_result.get("selected_columns", []):
            cname = str(sel.get("column") or "").casefold()
            tname = str(sel.get("table") or "")
            if cname and tname:
                unique_selected_by_col.setdefault(cname, set()).add(tname)

        filtered_hits: list[dict[str, Any]] = []
        for hit in column_hits:
            cname = str(hit.get("column") or "").casefold()
            tname = str(hit.get("table") or "")
            sel_tables = unique_selected_by_col.get(cname, set())
            if (
                cname not in ambig_col_norms
                and len(sel_tables) == 1
                and tname not in sel_tables
                and tname not in table_hits
            ):
                continue
            filtered_hits.append(hit)
        column_hits = filtered_hits

        warnings: list[str] = []
        if not column_hits and not ambiguous_links:
            warnings.append(
                "No explicit schema column name was found; "
                "infer requested output fields cautiously and "
                "ask for clarification if ambiguous."
            )
        if ambiguous_links:
            ambig_phrases = ", ".join(
                str(a.get("original_query_phrase")) for a in ambiguous_links[:3]
            )
            warnings.append(
                f"Ambiguous column reference(s) detected for phrase(s): {ambig_phrases}."
            )

        return {
            "original_question": question,
            "normalized_question": effective_question,
            "detected_language": norm.detected_language,
            "language_detection": norm.language_detection,
            "multilingual_normalization": norm.to_dict(),
            "intent": intent,
            "mentioned_tables": table_hits,
            "mentioned_columns": column_hits,
            "semantic_links": link_result.get("links", []),
            "ambiguous_column_links": ambiguous_links,
            "schema_tables": list(self.tables),
            "schema_column_count": sum(map(len, self.tables.values())),
            "projection_status": (
                "ambiguous_mentions"
                if ambiguous_links and not column_hits
                else ("explicit_mentions_found" if column_hits else "not_explicitly_resolved")
            ),
            "requires_llm_interpretation": not bool(column_hits),
            "warnings": warnings,
        }
