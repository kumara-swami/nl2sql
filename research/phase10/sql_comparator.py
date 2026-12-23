from __future__ import annotations

from collections import Counter
import math
import re
from typing import Any

import sqlglot
from sqlglot import exp


def normalize_sql_text(sql: str | None) -> str:
    """Deterministic lightweight SQL normalization for exact-match comparison."""
    if not sql:
        return ""
    cleaned = sql.strip().rstrip(";")
    try:
        parsed = sqlglot.parse_one(cleaned, read="sqlite")
        return re.sub(r"\s+", " ", parsed.sql(dialect="sqlite")).strip().casefold()
    except Exception:
        return re.sub(r"\s+", " ", cleaned).strip().casefold()


def sql_exact_match(generated_sql: str | None, expected_sql: str | None) -> bool:
    if not generated_sql or not expected_sql:
        return False
    return normalize_sql_text(generated_sql) == normalize_sql_text(expected_sql)


def _normalize_scalar(value: Any, float_tol: float = 1e-6) -> Any:
    if value is None:
        return ("__NULL__", None)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float)):
        fval = float(value)
        if math.isnan(fval) or math.isinf(fval):
            return ("float_special", str(fval))
        # Round to tolerance grid for deterministic hashability; exact compare checks float_tol
        return ("num", round(fval / float_tol) * float_tol)
    return ("str", str(value).strip())


def _scalars_equal(a: Any, b: Any, float_tol: float = 1e-6) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if math.isnan(float(a)) or math.isnan(float(b)):
            return False
        return math.isclose(float(a), float(b), rel_tol=float_tol, abs_tol=float_tol)
    return str(a).strip() == str(b).strip()


def query_requires_order(sql: str | None) -> bool:
    if not sql:
        return False
    try:
        parsed = sqlglot.parse_one(sql.strip().rstrip(";"), read="sqlite")
        return parsed.find(exp.Order) is not None
    except Exception:
        return bool(re.search(r"\border\s+by\b", sql, re.IGNORECASE))


def compare_results(
    actual_rows: list[dict[str, Any]] | None,
    expected_rows: list[dict[str, Any]] | None,
    *,
    order_sensitive: bool = False,
    strict_columns: bool = True,
    float_tol: float = 1e-6,
) -> dict[str, Any]:
    """
    Compare executed query results against independently verified expected rows.

    Handles NULLs, numeric float tolerance, duplicate-row multisets, empty
    results, column alignment, and order sensitivity.
    """
    if actual_rows is None or expected_rows is None:
        return {"match": False, "reason": "missing_result_set"}

    if len(actual_rows) == 0 and len(expected_rows) == 0:
        return {"match": True, "reason": "both_empty"}
    if len(actual_rows) != len(expected_rows):
        return {
            "match": False,
            "reason": f"row_count_mismatch:{len(actual_rows)}!={len(expected_rows)}",
        }

    exp_cols = [c.casefold() for c in expected_rows[0].keys()]
    act_cols = [c.casefold() for c in actual_rows[0].keys()]
    if strict_columns and set(exp_cols) != set(act_cols):
        return {
            "match": False,
            "reason": f"column_mismatch:{sorted(act_cols)}!={sorted(exp_cols)}",
        }

    if strict_columns:
        keys = exp_cols
        def _to_tuple(row: dict[str, Any]) -> tuple[Any, ...]:
            low = {str(k).casefold(): v for k, v in row.items()}
            return tuple(low.get(k) for k in keys)
    else:
        # Match by column position/values only when strict_columns=False
        def _to_tuple(row: dict[str, Any]) -> tuple[Any, ...]:
            return tuple(row.values())

    act_tuples = [_to_tuple(r) for r in actual_rows]
    exp_tuples = [_to_tuple(r) for r in expected_rows]

    if order_sensitive:
        for idx, (at, et) in enumerate(zip(act_tuples, exp_tuples)):
            if len(at) != len(et) or not all(_scalars_equal(a, b, float_tol) for a, b in zip(at, et)):
                return {"match": False, "reason": f"order_or_value_mismatch_at_row_{idx}"}
        return {"match": True, "reason": "ordered_exact_match"}

    # Order-insensitive multiset matching preserving duplicates
    act_norm = Counter(tuple(_normalize_scalar(x, float_tol) for x in t) for t in act_tuples)
    exp_norm = Counter(tuple(_normalize_scalar(x, float_tol) for x in t) for t in exp_tuples)
    if act_norm == exp_norm:
        return {"match": True, "reason": "multiset_match"}
    return {"match": False, "reason": "value_or_duplicate_mismatch"}


def schema_linking_prf1(
    predicted: set[str] | list[str],
    gold: set[str] | list[str],
) -> dict[str, float | None]:
    p_set = {str(x).strip().casefold() for x in predicted if str(x).strip()}
    g_set = {str(x).strip().casefold() for x in gold if str(x).strip()}
    if not g_set and not p_set:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    if not p_set:
        return {"precision": 0.0, "recall": 0.0, "f1": 0.0}
    if not g_set:
        return {"precision": 0.0, "recall": None, "f1": 0.0}
    tp = len(p_set & g_set)
    prec = tp / len(p_set)
    rec = tp / len(g_set)
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
    }
