from __future__ import annotations

from typing import Any


class QueryPlanner:
    """Create a conservative, inspectable plan; SQL generation is a later step."""

    def __init__(self, schema: dict[str, Any]):
        self.schema = schema or {}

    def build_plan(self, analysis: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(analysis, dict) or "intent" not in analysis:
            raise ValueError("Question analysis with intent is required.")
        intent = analysis["intent"]
        mentioned = analysis.get("mentioned_columns", [])
        mentioned_tables = analysis.get("mentioned_tables", [])
        relationships = self.schema.get("_relationships", [])
        if not isinstance(relationships, list):
            relationships = []
        relevant_relationships = [r for r in relationships if isinstance(r, dict) and
            (not mentioned_tables or r.get("left_table") in mentioned_tables or r.get("right_table") in mentioned_tables)]
        join_required = "join" in intent.get("intents", []) or (
            len({c.get("table") for c in mentioned}) > 1)
        warnings = list(analysis.get("warnings", []))
        if join_required and not relevant_relationships:
            warnings.append("A multi-table query may be needed, but no relationship candidate is available. Do not invent a JOIN key.")
        if len(relevant_relationships) > 1:
            warnings.append("Multiple relationship candidates are available; choose only after checking which one matches the requested entities and columns.")
        if join_required and len(relevant_relationships) == 1:
            warnings.append("The available relationship is inferred metadata unless independently confirmed as a declared foreign key.")
        return {
            "plan_version": 1,
            "question": analysis.get("original_question", ""),
            "operation": intent.get("primary_intent", "lookup"),
            "operations": intent.get("intents", ["lookup"]),
            "tables": mentioned_tables or analysis.get("schema_tables", []),
            "explicit_output_candidates": mentioned,
            "join": {
                "required_or_likely": bool(join_required),
                "relationship_candidates": relevant_relationships,
                "must_not_invent_key": True,
            },
            "filters": {"needs_filter_interpretation": "filter" in intent.get("intents", [])},
            "aggregation": {"type": next((x for x in ("count", "average", "sum", "minimum", "maximum") if x in intent.get("intents", [])), None)},
            "ordering": {"requested": "sort" in intent.get("intents", []), "direction_hint": intent.get("sort_direction_hint")},
            "distinct": "distinct" in intent.get("intents", []),
            "language_hints": intent.get("language_hints", {}),
            "needs_clarification": bool(warnings and (join_required and not relevant_relationships)),
            "warnings": warnings,
            "sql_generation_instruction": "Generate read-only SQL only from verified schema identifiers and validated relationship candidates. Preserve exact physical identifiers. Do not invent columns, tables, or join keys.",
        }
