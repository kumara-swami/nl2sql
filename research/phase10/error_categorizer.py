from __future__ import annotations

from collections import Counter
from typing import Any


FAILURE_TAXONOMY = (
    "language_detection_failure",
    "translation_normalization_failure",
    "schema_linking_failure",
    "incorrect_table_selection",
    "incorrect_column_selection",
    "missing_or_incorrect_join",
    "incorrect_aggregation",
    "where_having_confusion",
    "incorrect_grouping",
    "incorrect_sort_or_limit",
    "query_ir_construction_failure",
    "conversation_context_loss",
    "ambiguous_query_not_clarified",
    "sql_syntax_error",
    "sql_validation_rejection",
    "sql_execution_failure",
    "result_comparison_mismatch",
    "resource_timeout",
)

ROOT_CAUSE_OWNERS = ("architecture", "model", "dataset", "evaluator")


def categorize_failure(record: dict[str, Any]) -> dict[str, str]:
    """Assign a primary failure category and root-cause owner deterministically."""
    is_effective_pass = (
        record.get("semantic_accurate") is True
        and not record.get("validation_rejected")
        and record.get("execution_ok") is not False
    )
    if is_effective_pass:
        return {"category": "none", "owner": "none"}

    explicit = record.get("error_category")
    if explicit in FAILURE_TAXONOMY:
        owner = record.get("root_cause_owner") or _infer_owner(explicit)
        return {"category": explicit, "owner": owner}

    if record.get("timed_out"):
        return {"category": "resource_timeout", "owner": "model"}
    if record.get("expected_language") and record.get("detected_language") != record.get("expected_language"):
        return {"category": "language_detection_failure", "owner": "architecture"}
    if record.get("normalization_ok") is False:
        return {"category": "translation_normalization_failure", "owner": "architecture"}
    if record.get("syntax_valid") is False:
        return {"category": "sql_syntax_error", "owner": "model"}
    if record.get("validation_rejected"):
        reason = str(record.get("validation_reason", "")).casefold()
        if "having" in reason:
            return {"category": "where_having_confusion", "owner": "model"}
        return {"category": "sql_validation_rejection", "owner": "model"}
    if record.get("execution_ok") is False:
        return {"category": "sql_execution_failure", "owner": "model"}
    if record.get("comparison_reason") == "column_mismatch":
        return {"category": "incorrect_column_selection", "owner": "model"}
    return {"category": "result_comparison_mismatch", "owner": "model"}


def _infer_owner(category: str) -> str:
    if category in {"language_detection_failure", "translation_normalization_failure", "query_ir_construction_failure", "conversation_context_loss", "ambiguous_query_not_clarified", "schema_linking_failure"}:
        return "architecture"
    if category in {"result_comparison_mismatch"}:
        return "evaluator"
    return "model"


def failure_distribution(records: list[dict[str, Any]]) -> dict[str, Any]:
    cats: Counter[str] = Counter()
    owners: Counter[str] = Counter()
    for rec in records:
        if (
            rec.get("semantic_accurate") is True
            and not rec.get("validation_rejected")
            and rec.get("execution_ok") is not False
        ):
            continue
        info = categorize_failure(rec)
        cats[info["category"]] += 1
        owners[info["owner"]] += 1
    return {
        "total_failures": sum(cats.values()),
        "by_category": dict(cats.most_common()),
        "by_owner": dict(owners.most_common()),
    }
