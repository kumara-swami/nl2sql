from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any


@dataclass
class EvaluationRecord:
    question: str
    mode: str  # "unit" | "fakellm" | "live_qwen" | "benchmark"
    language: str = "en"  # "en" | "te" | "mixed" | "transliterated_te"
    expected_language: str | None = None
    detected_language: str | None = None
    normalization_ok: bool | None = None
    intent_id: str | None = None
    ir_equivalent: bool | None = None
    ir_accurate: bool | None = None
    preprocessing_latency_s: float | None = None
    expected_sql: str | None = None
    generated_sql: str | None = None
    expected_rows: list[dict[str, Any]] | None = None
    actual_rows: list[dict[str, Any]] | None = None
    syntax_valid: bool | None = None
    schema_valid: bool | None = None
    consistency_valid: bool | None = None
    gate_accepted: bool | None = None
    sql_valid: bool = False
    execution_ok: bool = False
    execution_accurate: bool | None = None
    strict_result_match: bool | None = None
    conversational_update_ok: bool | None = None
    plan_accurate: bool | None = None
    table_ok: bool | None = None
    column_ok: bool | None = None
    filter_ok: bool | None = None
    aggregation_ok: bool | None = None
    intent_ok: bool | None = None
    top_n_ok: bool | None = None
    join_ok: bool | None = None
    clarification_requested: bool = False
    clarification_appropriate: bool | None = None
    retry_used: bool = False
    correction_succeeded: bool | None = None
    validation_rejected: bool = False
    inference_s: float | None = None
    prompt_tokens: int | None = None
    eval_tokens: int | None = None
    total_latency_s: float | None = None


class QueryEvaluator:
    """
    Lightweight, reproducible Phase 4/10 evaluation metrics aggregator.

    Keeps unit, FakeLLM, live Qwen, and future benchmark runs strictly separated
    so synthetic runs are never blended into live-model accuracy claims.
    """

    def __init__(self) -> None:
        self.records: list[EvaluationRecord] = []

    def add_record(self, rec: EvaluationRecord) -> None:
        self.records.append(rec)

    @staticmethod
    def normalize_sql(sql: str | None) -> str:
        if not sql:
            return ""
        return re.sub(r"\s+", " ", sql.strip().rstrip(";")).casefold()

    @staticmethod
    def _rate(values: list[bool | None]) -> float | None:
        present = [v for v in values if v is not None]
        if not present:
            return None
        return round(sum(1 for v in present if v) / len(present), 4)

    @staticmethod
    def _avg(values: list[float | int | None]) -> float | None:
        present = [float(v) for v in values if v is not None]
        if not present:
            return None
        return round(sum(present) / len(present), 4)

    def summarize(self, mode: str | None = None) -> dict[str, Any]:
        subset = [r for r in self.records if mode is None or r.mode == mode]
        if not subset:
            return {"mode": mode or "all", "count": 0}

        exact_matches = [
            (self.normalize_sql(r.generated_sql) == self.normalize_sql(r.expected_sql))
            if r.expected_sql
            else None
            for r in subset
        ]
        exec_acc = [
            r.execution_accurate
            if r.execution_accurate is not None
            else (
                (r.actual_rows == r.expected_rows)
                if (r.expected_rows is not None and r.actual_rows is not None)
                else None
            )
            for r in subset
        ]
        corr_outcomes = [
            r.correction_succeeded
            for r in subset
            if r.retry_used and r.correction_succeeded is not None
        ]

        # Enforce metric integrity: validation-rejected SQL must never count as gate-accepted or execution-accurate.
        gate_vals = [
            (False if r.validation_rejected else r.gate_accepted)
            if r.gate_accepted is not None
            else (not r.validation_rejected and bool(r.sql_valid))
            for r in subset
        ]
        eff_exec_acc = [
            False if r.validation_rejected else v
            for r, v in zip(subset, exec_acc)
        ]
        eff_strict = [
            (False if r.validation_rejected else r.strict_result_match)
            if r.strict_result_match is not None
            else (
                False if r.validation_rejected else (
                    (r.actual_rows == r.expected_rows)
                    if (r.expected_rows is not None and r.actual_rows is not None)
                    else None
                )
            )
            for r in subset
        ]

        return {
            "mode": mode or "mixed_all",
            "count": len(subset),
            "sql_generation": {
                "valid_sql_rate": self._rate([bool(r.sql_valid) and not r.validation_rejected for r in subset]),
                "validation_gate_acceptance_rate": self._rate(gate_vals),
                "sql_syntax_validity_rate": self._rate([r.syntax_valid for r in subset]),
                "schema_validity_rate": self._rate([r.schema_valid for r in subset]),
                "sql_plan_consistency_rate": self._rate([r.consistency_valid for r in subset]),
                "exact_match_rate": self._rate(exact_matches),
                "execution_accuracy": self._rate(eff_exec_acc),
                "strict_full_result_match_rate": self._rate(eff_strict),
                "query_plan_accuracy": self._rate([r.plan_accurate for r in subset]),
                "query_ir_accuracy": self._rate([r.ir_accurate for r in subset]),
                "normalization_accuracy": self._rate([r.normalization_ok for r in subset]),
                "conversational_update_accuracy": self._rate([r.conversational_update_ok for r in subset]),
            },
            "semantic_interpretation": {
                "table_selection_accuracy": self._rate([r.table_ok for r in subset]),
                "column_selection_accuracy": self._rate([r.column_ok for r in subset]),
                "filter_extraction_accuracy": self._rate([r.filter_ok for r in subset]),
                "aggregation_target_accuracy": self._rate([r.aggregation_ok for r in subset]),
                "intent_classification_accuracy": self._rate([r.intent_ok for r in subset]),
                "top_n_interpretation_accuracy": self._rate([r.top_n_ok for r in subset]),
                "join_path_accuracy": self._rate([r.join_ok for r in subset]),
            },
            "reliability": {
                "clarification_rate": self._rate([r.clarification_requested for r in subset]),
                "appropriate_clarification_rate": self._rate([r.clarification_appropriate for r in subset]),
                "sql_correction_success_rate": self._rate(corr_outcomes),
                "sql_validation_rejection_rate": self._rate([r.validation_rejected for r in subset]),
                "execution_failure_rate": self._rate([not r.execution_ok for r in subset]),
            },
            "performance": {
                "avg_inference_latency_s": self._avg([r.inference_s for r in subset]),
                "avg_preprocessing_latency_s": self._avg([r.preprocessing_latency_s for r in subset]),
                "avg_prompt_tokens": self._avg([r.prompt_tokens for r in subset]),
                "avg_generation_tokens": self._avg([r.eval_tokens for r in subset]),
                "avg_total_request_latency_s": self._avg([r.total_latency_s for r in subset]),
            },
            "multilingual": self._multilingual_breakdown(subset),
        }

    def _multilingual_breakdown(self, subset: list[EvaluationRecord]) -> dict[str, Any]:
        by_lang: dict[str, list[EvaluationRecord]] = {}
        for r in subset:
            by_lang.setdefault(r.language or "en", []).append(r)

        per_language: dict[str, Any] = {}
        exec_rates: list[float] = []
        strict_rates: list[float] = []
        gate_rates: list[float] = []
        detect_rates: list[float] = []
        ir_rates: list[float] = []
        for lang, items in sorted(by_lang.items()):
            det_ok = self._rate([
                (r.detected_language == (r.expected_language or r.language))
                if r.detected_language is not None
                else None
                for r in items
            ])
            ex_acc = self._rate([
                False if r.validation_rejected else (
                    r.execution_accurate
                    if r.execution_accurate is not None
                    else (
                        (r.actual_rows == r.expected_rows)
                        if (r.expected_rows is not None and r.actual_rows is not None)
                        else None
                    )
                )
                for r in items
            ])
            strict_acc = self._rate([
                (False if r.validation_rejected else r.strict_result_match)
                if r.strict_result_match is not None
                else None
                for r in items
            ])
            gate_ok = self._rate([
                (False if r.validation_rejected else r.gate_accepted)
                if r.gate_accepted is not None
                else (not r.validation_rejected and bool(r.sql_valid))
                for r in items
            ])
            ir_eq = self._rate([r.ir_equivalent for r in items])
            ir_acc = self._rate([r.ir_accurate for r in items])
            norm_acc = self._rate([r.normalization_ok for r in items])
            plan_acc = self._rate([r.plan_accurate for r in items])
            sql_ok = self._rate([bool(r.sql_valid) and not r.validation_rejected for r in items])
            per_language[lang] = {
                "count": len(items),
                "language_detection_accuracy": det_ok,
                "normalization_accuracy": norm_acc,
                "query_ir_accuracy": ir_acc,
                "ir_equivalence_rate": ir_eq,
                "query_plan_accuracy": plan_acc,
                "valid_sql_rate": sql_ok,
                "validation_gate_acceptance_rate": gate_ok,
                "execution_accuracy": ex_acc,
                "strict_full_result_match_rate": strict_acc,
                "avg_preprocessing_latency_s": self._avg([r.preprocessing_latency_s for r in items]),
                "avg_inference_latency_s": self._avg([r.inference_s for r in items]),
                "avg_total_latency_s": self._avg([r.total_latency_s for r in items]),
            }
            if ex_acc is not None:
                exec_rates.append(ex_acc)
            if strict_acc is not None:
                strict_rates.append(strict_acc)
            if gate_ok is not None:
                gate_rates.append(gate_ok)
            if det_ok is not None:
                detect_rates.append(det_ok)
            if ir_eq is not None:
                ir_rates.append(ir_eq)

        return {
            "per_language": per_language,
            "macro_avg_execution_accuracy": (
                round(sum(exec_rates) / len(exec_rates), 4) if exec_rates else None
            ),
            "macro_avg_strict_full_result_match_rate": (
                round(sum(strict_rates) / len(strict_rates), 4) if strict_rates else None
            ),
            "macro_avg_gate_acceptance_rate": (
                round(sum(gate_rates) / len(gate_rates), 4) if gate_rates else None
            ),
            "macro_avg_detection_accuracy": (
                round(sum(detect_rates) / len(detect_rates), 4) if detect_rates else None
            ),
            "macro_avg_ir_equivalence_rate": (
                round(sum(ir_rates) / len(ir_rates), 4) if ir_rates else None
            ),
        }
