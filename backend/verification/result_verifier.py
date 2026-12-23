from __future__ import annotations

from typing import Any


class ResultVerifier:
    """Check execution-result integrity and explicit, testable expectations.

    Without an independently supplied expected result, this module does not claim
    to prove semantic correctness of arbitrary natural-language requests.
    """

    def verify(
        self,
        execution_result: dict[str, Any],
        plan: dict[str, Any] | None = None,
        expected: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        plan = plan or {}
        issues: list[str] = []
        if not execution_result or not execution_result.get("success"):
            return {
                "verified": False,
                "status": "execution_failed",
                "issues": [(execution_result or {}).get("error", "No execution result was supplied.")],
                "checks": {"execution": False},
            }

        columns = execution_result.get("columns", [])
        rows = execution_result.get("rows", [])
        count = execution_result.get("row_count")
        integrity_ok = isinstance(columns, list) and isinstance(rows, list) and count == len(rows)
        if not integrity_ok:
            issues.append("Result metadata is inconsistent with the returned rows.")

        requested = plan.get("requested_columns") or plan.get("expected_columns")
        projection_ok = None
        if requested:
            normalized_actual = {str(c).strip().casefold() for c in columns}
            missing = [c for c in requested if str(c).strip().casefold() not in normalized_actual]
            projection_ok = not missing
            if missing:
                issues.append(f"Requested output columns are missing: {missing}")

        expected_ok = None
        if expected is not None:
            exp_columns = expected.get("columns")
            exp_rows = expected.get("rows")
            if exp_columns is not None and columns != exp_columns:
                expected_ok = False
                issues.append("Returned columns do not match the golden expected columns.")
            if exp_rows is not None and rows != exp_rows:
                expected_ok = False
                issues.append("Returned rows do not match the golden expected rows.")
            if expected_ok is None:
                expected_ok = True

        checks = {
            "execution": True,
            "result_integrity": integrity_ok,
            "requested_projection": projection_ok,
            "golden_expectation": expected_ok,
        }
        verified = integrity_ok and projection_ok is not False and expected_ok is not False
        if expected is None:
            status = "integrity_checked_semantics_unproven" if verified else "failed"
        else:
            status = "golden_match" if verified else "golden_mismatch"

        return {
            "verified": verified,
            "status": status,
            "issues": issues,
            "checks": checks,
            "returned_row_count": count,
            "truncated": bool(execution_result.get("truncated", False)),
        }
