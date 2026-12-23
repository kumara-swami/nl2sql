from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .dataset_loader import load_jsonl, sha256_file


# Context-dependent dialogue specifications for the 5 conversational follow-up intents
# (intent_096..intent_100 x 4 languages = 20 records).
# All records remain 'unreviewed' until actual human review!
DIALOGUE_TEMPLATES: dict[str, dict[str, Any]] = {
    "intent_096": {
        "conversation_id": "conv_eval_01",
        "database_id": "students",
        "turn_index": 2,
        "initial_question": "Show students in CSE department.",
        "initial_expected_sql": "SELECT * FROM students WHERE department = 'CSE'",
        "previous_turns": [{"turn_index": 1, "role": "user", "text": "Show students in CSE department."}],
        "previous_query_ir": {
            "required_tables": ["students"],
            "where": {"column": "department", "operator": "=", "value": "CSE"},
            "aggregations": [],
        },
        "expected_query_ir_update": {"op": "set_aggregation", "aggregation": "COUNT(*)"},
        "expected_final_sql": "SELECT COUNT(*) FROM students WHERE department = 'CSE'",
        "clarification_requirement": "none",
        "context_dependency_classification": "pseudo_table_scope_reference",
        "note": "Original SQL used pseudo-table 'previous_scope'; requires Turn 1 filter scope.",
    },
    "intent_097": {
        "conversation_id": "conv_eval_02",
        "database_id": "students",
        "turn_index": 2,
        "initial_question": "Show students in CSE department who scored above 80 marks.",
        "initial_expected_sql": "SELECT * FROM students WHERE department = 'CSE' AND marks > 80",
        "previous_turns": [{"turn_index": 1, "role": "user", "text": "Show students in CSE department who scored above 80 marks."}],
        "previous_query_ir": {
            "required_tables": ["students"],
            "where": {"logical_operator": "AND", "conditions": ["department = 'CSE'", "marks > 80"]},
            "aggregations": [],
        },
        "expected_query_ir_update": {"op": "set_aggregation", "aggregation": "AVG(marks)"},
        "expected_final_sql": "SELECT AVG(marks) FROM students WHERE department = 'CSE' AND marks > 80",
        "clarification_requirement": "none",
        "context_dependency_classification": "pseudo_table_scope_reference",
        "note": "Original SQL used pseudo-table 'previous_scope'; requires Turn 1 filter scope.",
    },
    "intent_098": {
        "conversation_id": "conv_eval_03",
        "database_id": "students",
        "turn_index": 2,
        "initial_question": "Show students in CSE department.",
        "initial_expected_sql": "SELECT * FROM students WHERE department = 'CSE'",
        "previous_turns": [{"turn_index": 1, "role": "user", "text": "Show students in CSE department."}],
        "previous_query_ir": {
            "required_tables": ["students"],
            "where": {"column": "department", "operator": "=", "value": "CSE"},
            "aggregations": [],
        },
        "expected_query_ir_update": {"op": "set_order_by", "column": "marks", "direction": "DESC"},
        "expected_final_sql": "SELECT * FROM students WHERE department = 'CSE' ORDER BY marks DESC",
        "clarification_requirement": "may_require_clarification_if_metric_ambiguous",
        "context_dependency_classification": "clause_fragment_order_by",
        "note": "Original SQL fragment 'ORDER BY metric DESC' is an intentional follow-up delta; human must confirm target metric column.",
    },
    "intent_099": {
        "conversation_id": "conv_eval_04",
        "database_id": "customers",
        "turn_index": 2,
        "initial_question": "Show customers from Visakhapatnam.",
        "initial_expected_sql": "SELECT * FROM customers WHERE city = 'Visakhapatnam'",
        "previous_turns": [{"turn_index": 1, "role": "user", "text": "Show customers from Visakhapatnam."}],
        "previous_query_ir": {
            "required_tables": ["customers"],
            "where": {"column": "city", "operator": "=", "value": "Visakhapatnam"},
            "aggregations": [],
        },
        "expected_query_ir_update": {"op": "replace_filter", "column": "city", "old_value": "Visakhapatnam", "new_value": "Hyderabad"},
        "expected_final_sql": "SELECT * FROM customers WHERE city = 'Hyderabad'",
        "clarification_requirement": "none",
        "context_dependency_classification": "clause_fragment_where_replace",
        "note": "Original SQL fragment 'WHERE city = ''Hyderabad''' is an intentional filter-replacement delta.",
    },
    "intent_100": {
        "conversation_id": "conv_eval_05",
        "database_id": "students",
        "turn_index": 2,
        "initial_question": "Show students in CSE department who scored above 80 marks.",
        "initial_expected_sql": "SELECT * FROM students WHERE department = 'CSE' AND marks > 80",
        "previous_turns": [{"turn_index": 1, "role": "user", "text": "Show students in CSE department who scored above 80 marks."}],
        "previous_query_ir": {
            "required_tables": ["students"],
            "where": {"logical_operator": "AND", "conditions": ["department = 'CSE'", "marks > 80"]},
            "aggregations": [],
        },
        "expected_query_ir_update": {"op": "remove_filter", "column": "marks"},
        "expected_final_sql": "SELECT * FROM students WHERE department = 'CSE'",
        "clarification_requirement": "none",
        "context_dependency_classification": "ir_directive_remove_filter",
        "note": "Original SQL 'REMOVE FILTER marks' is an intentional IR directive delta.",
    },
}


def build_conversational_annotations(dataset_path: str | Path, output_path: str | Path) -> dict[str, Any]:
    records = load_jsonl(dataset_path)
    followups = [r for r in records if r.get("category") == "conversational_followup"]
    derived = []
    for rec in followups:
        tpl = DIALOGUE_TEMPLATES[str(rec["intent_id"])]
        derived.append({
            "record_id": rec["id"],
            "intent_id": rec["intent_id"],
            "language": rec["language"],
            "original_expected_sql_fragment": rec["expected_sql"],
            "conversation_id": tpl["conversation_id"],
            "database_id": tpl["database_id"],
            "turn_index": tpl["turn_index"],
            "initial_question": tpl["initial_question"],
            "initial_expected_sql": tpl["initial_expected_sql"],
            "previous_turns": tpl["previous_turns"],
            "previous_query_ir": tpl["previous_query_ir"],
            "current_followup_question": rec["question"],
            "expected_query_ir_update": tpl["expected_query_ir_update"],
            "expected_final_sql": tpl["expected_final_sql"],
            "expected_final_result": None,  # Populated ONLY after human review!
            "clarification_requirement": tpl["clarification_requirement"],
            "context_dependency_classification": tpl["context_dependency_classification"],
            "annotation_note": tpl["note"],
            "language_tag_flag": "needs_review_no_latin_script" if rec["id"] == "intent_096_mixed" else "ok_pending_human_review",
            "validation_status": "unreviewed",
        })

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        for item in derived:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")

    return {
        "count": len(derived),
        "conversations": len({d["conversation_id"] for d in derived}),
        "output_path": str(out),
        "output_sha256": sha256_file(out),
    }


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[2]
    info = build_conversational_annotations(
        repo / "backend" / "evaluation" / "datasets" / "english_telugu_nl2sql.jsonl",
        repo / "research" / "phase10" / "artifacts" / "conversational_annotations.jsonl",
    )
    print(json.dumps(info, indent=2))
