from __future__ import annotations

from collections import defaultdict
import statistics
from typing import Any

from .sql_comparator import schema_linking_prf1, sql_exact_match
from .statistics import clustered_bootstrap_ci_95, wilson_ci_95


def _ratio(num: int, den: int) -> dict[str, Any]:
    return {
        "numerator": num,
        "denominator": den,
        "value": round(num / den, 4) if den > 0 else None,
    }


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return round(s[idx], 4)


def compute_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Compute strictly separated Phase 10 evaluation metrics (Groups A-K).

    Enforces integrity rule: validation-rejected SQL NEVER counts as
    gate-accepted, executed successfully, or semantically accurate.
    """
    n = len(records)
    if n == 0:
        return {"sample_count": 0}

    em_num = em_den = 0
    syn_num = syn_den = 0
    gate_num = gate_den = 0
    exec_num = exec_den = 0
    sem_num = sem_den = 0
    lang_num = lang_den = 0
    norm_num = norm_den = 0
    conv_num = conv_den = 0

    tbl_precs: list[float] = []
    tbl_recs: list[float] = []
    tbl_f1s: list[float] = []
    col_precs: list[float] = []
    col_recs: list[float] = []
    col_f1s: list[float] = []

    inf_latencies: list[float] = []
    e2e_latencies: list[float] = []
    sql_latencies: list[float] = []
    prompt_tokens: list[int] = []
    peak_ram_mb: list[float] = []

    by_lang: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for rec in records:
        by_lang[str(rec.get("language", "unknown"))].append(rec)

        if rec.get("expected_sql"):
            em_den += 1
            if sql_exact_match(rec.get("generated_sql"), rec.get("expected_sql")):
                em_num += 1

        if rec.get("syntax_valid") is not None:
            syn_den += 1
            if rec.get("syntax_valid"):
                syn_num += 1

        rejected = bool(rec.get("validation_rejected", False))
        gate_den += 1
        gate_ok = (not rejected) and bool(rec.get("gate_accepted", False))
        if gate_ok:
            gate_num += 1

        if gate_ok:
            exec_den += 1
            if rec.get("execution_ok"):
                exec_num += 1

        # Semantic execution accuracy counts ALL tested questions; rejected => False!
        sem_den += 1
        sem_ok = (not rejected) and bool(rec.get("execution_ok")) and bool(rec.get("semantic_accurate"))
        if sem_ok:
            sem_num += 1

        if rec.get("expected_language") is not None:
            lang_den += 1
            if rec.get("detected_language") == rec.get("expected_language"):
                lang_num += 1

        if rec.get("normalization_ok") is not None:
            norm_den += 1
            if rec.get("normalization_ok"):
                norm_num += 1

        if rec.get("conversational_update_ok") is not None:
            conv_den += 1
            if rec.get("conversational_update_ok"):
                conv_num += 1

        if rec.get("gold_tables") is not None and rec.get("predicted_tables") is not None:
            tp = schema_linking_prf1(rec["predicted_tables"], rec["gold_tables"])
            if tp["precision"] is not None:
                tbl_precs.append(tp["precision"])
            if tp["recall"] is not None:
                tbl_recs.append(tp["recall"])
            if tp["f1"] is not None:
                tbl_f1s.append(tp["f1"])

        if rec.get("gold_columns") is not None and rec.get("predicted_columns") is not None:
            cp = schema_linking_prf1(rec["predicted_columns"], rec["gold_columns"])
            if cp["precision"] is not None:
                col_precs.append(cp["precision"])
            if cp["recall"] is not None:
                col_recs.append(cp["recall"])
            if cp["f1"] is not None:
                col_f1s.append(cp["f1"])

        if rec.get("inference_latency_s") is not None:
            inf_latencies.append(float(rec["inference_latency_s"]))
        if rec.get("e2e_latency_s") is not None:
            e2e_latencies.append(float(rec["e2e_latency_s"]))
        if rec.get("sql_latency_ms") is not None:
            sql_latencies.append(float(rec["sql_latency_ms"]))
        if rec.get("prompt_tokens") is not None:
            prompt_tokens.append(int(rec["prompt_tokens"]))
        if rec.get("peak_ram_mb") is not None:
            peak_ram_mb.append(float(rec["peak_ram_mb"]))

    per_language = {}
    lang_sem_rates = []
    for lang, items in sorted(by_lang.items()):
        l_ok = sum(
            1 for r in items
            if (not r.get("validation_rejected")) and r.get("execution_ok") and r.get("semantic_accurate")
        )
        per_language[lang] = {
            "count": len(items),
            "semantic_execution_accuracy": _ratio(l_ok, len(items)),
            "wilson_95": wilson_ci_95(l_ok, len(items)),
        }
        lang_sem_rates.append(l_ok / len(items))

    sanitized_for_boot = [
        {
            "intent_id": r.get("intent_id") or r.get("id"),
            "semantic_accurate": (not r.get("validation_rejected")) and bool(r.get("execution_ok")) and bool(r.get("semantic_accurate")),
        }
        for r in records
    ]

    return {
        "sample_count": n,
        "sql_exact_match": _ratio(em_num, em_den),
        "valid_sql_rate": _ratio(syn_num, syn_den),
        "validation_acceptance_rate": _ratio(gate_num, gate_den),
        "execution_success_rate_of_accepted": _ratio(exec_num, exec_den),
        "semantic_execution_accuracy": _ratio(sem_num, sem_den),
        "semantic_wilson_95": wilson_ci_95(sem_num, sem_den),
        "semantic_clustered_bootstrap_95": clustered_bootstrap_ci_95(sanitized_for_boot),
        "language_detection_accuracy": _ratio(lang_num, lang_den),
        "normalization_accuracy": _ratio(norm_num, norm_den),
        "conversational_update_accuracy": _ratio(conv_num, conv_den),
        "schema_linking": {
            "table_precision": round(statistics.mean(tbl_precs), 4) if tbl_precs else None,
            "table_recall": round(statistics.mean(tbl_recs), 4) if tbl_recs else None,
            "table_f1": round(statistics.mean(tbl_f1s), 4) if tbl_f1s else None,
            "column_precision": round(statistics.mean(col_precs), 4) if col_precs else None,
            "column_recall": round(statistics.mean(col_recs), 4) if col_recs else None,
            "column_f1": round(statistics.mean(col_f1s), 4) if col_f1s else None,
        },
        "performance": {
            "median_inference_s": round(statistics.median(inf_latencies), 4) if inf_latencies else None,
            "p95_inference_s": _percentile(inf_latencies, 95),
            "median_e2e_s": round(statistics.median(e2e_latencies), 4) if e2e_latencies else None,
            "p95_e2e_s": _percentile(e2e_latencies, 95),
            "median_sql_ms": round(statistics.median(sql_latencies), 4) if sql_latencies else None,
            "mean_prompt_tokens": round(statistics.mean(prompt_tokens), 2) if prompt_tokens else None,
            "max_peak_ram_mb": round(max(peak_ram_mb), 2) if peak_ram_mb else None,
        },
        "per_language": per_language,
        "macro_semantic_execution_accuracy": round(statistics.mean(lang_sem_rates), 4) if lang_sem_rates else None,
    }
