# Phase 10 — Evaluation Protocol & Metric Definitions

**Implementation:** `research/phase10/metrics.py`, `research/phase10/sql_comparator.py`, `research/phase10/statistics.py`, `research/phase10/error_categorizer.py`

> **Golden Rule:** Never combine SQL parse validity, gate acceptance, execution success, and semantic accuracy into a single headline number. Every reported metric must state its exact **numerator**, **denominator**, **exclusions**, and **sample count (`n`)**.

---

## 1. Metric Definitions (Groups A–K)

| Group | Metric | Mathematical / Implementation Definition | Rules & Edge Cases |
|---|---|---|---|
| **A** | **SQL Exact Match (EM)** | `#{normalize(sql_gen) == normalize(sql_gold)} / n_with_gold_sql` | Uses SQLGlot SQLite canonical formatting + strip trailing `;` + casefold. Never drops clauses/predicates. Reported separately from EX. |
| **B** | **Execution Accuracy (EX)** | `#{compare(rows_act, rows_exp) == True} / n` | NULL equals NULL (`__NULL__` sentinel). Float tolerance: `rel_tol=abs_tol=1e-6`. Empty==empty (`True`). Duplicate rows preserved via multiset `Counter`. **Order-sensitive** whenever `ORDER BY` is present in gold SQL. Strict column matching reported separately from lenient value-only matching. |
| **C** | **Official Test-Suite Accuracy** | Official evaluator script (`test-suite-sql-eval` / Spider `evaluation.py` / CoSQL / BIRD EX+VES) | Used verbatim when reporting external benchmarks; custom approximations are never labeled "official". |
| **D** | **Valid SQL Rate** | `#{sql_parses_in_sqlglot} / n` | Syntax only — NOT semantic correctness. |
| **E** | **Validation Acceptance Rate** | `#{not validation_rejected and gate_accepted} / n` | Validation-rejected SQL ALWAYS counts as `False` even if caller sets `gate_accepted=True`. |
| **F** | **Execution Success Rate** | `#{execution_ok} / n_gate_accepted` | Conditional on gate acceptance (no runtime SQLite errors/timeouts). |
| **G** | **Semantic Execution Accuracy** | `#{not validation_rejected and execution_ok and semantic_accurate} / n` | Denominator is ALL tested questions `n`. Validation-rejected SQL **never** counts as semantically correct. |
| **H** | **Schema Linking (P / R / F1)** | `TP = |pred ∩ gold|`, `P = TP/|pred|`, `R = TP/|gold|`, `F1 = 2PR/(P+R)` | Computed separately for tables and columns on annotated records. |
| **I** | **Conversational Accuracy** | Turn-level `conversational_update_ok` rate, filter replacement, aggregation/projection preservation, clarification appropriateness | Follow-ups evaluated **with** prior-turn state (NOT standalone SQL). |
| **J** | **Multilingual Quality** | Language detection accuracy, normalization accuracy, per-language EX (`en`, `te`, `mixed`, `transliterated_te`), macro-average, cross-language IR equivalence | Per-language Wilson 95% CIs + intent-clustered bootstrap 95% CIs. |
| **K** | **Performance** | Median & P95 inference latency (`s`), median & P95 E2E latency (`s`), median SQL exec latency (`ms`), mean prompt tokens, max peak RAM (`MB`) | First cold-load call recorded and noted separately if model was unloaded. |

---

## 2. Statistical Analysis Protocol

- **Binomial proportion CI:** Wilson score 95% CI (`wilson_ci_95`).
- **Clustered CI (multilingual):** Intent-clustered bootstrap 95% CI (`2,000` resamples, grouped by `intent_id`, `seed=42`) so 4 translations of one intent are not treated as 4 independent semantic intents.
- **Paired comparison:** Exact two-sided McNemar test (`mcnemar_exact_test`) on aligned question IDs (Full Pipeline vs Prompt-Only Baseline, Full vs Ablation).
- **Small-sample caution:** Disclose wide CIs explicitly whenever `n_clusters < 50` and avoid over-claiming significance.

---

## 3. Failure Taxonomy (18 Categories)

Every non-passing record (including any `validation_rejected=True` or `execution_ok=False` record) is assigned one primary category and one root-cause owner (`architecture | model | dataset | evaluator`):
`language_detection_failure`, `translation_normalization_failure`, `schema_linking_failure`, `incorrect_table_selection`, `incorrect_column_selection`, `missing_or_incorrect_join`, `incorrect_aggregation`, `where_having_confusion`, `incorrect_grouping`, `incorrect_sort_or_limit`, `query_ir_construction_failure`, `conversation_context_loss`, `ambiguous_query_not_clarified`, `sql_syntax_error`, `sql_validation_rejection`, `sql_execution_failure`, `result_comparison_mismatch`, `resource_timeout`.
