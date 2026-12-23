# Phase 7.1 – Multilingual Semantic Accuracy and Conversational Stabilization Completion Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Phase Scope:** Phase 7.1 ONLY (Phase 8 NOT started)  
**Pre-Change Backup:** `backups/source_phase7_1_prechange_20261222.zip` (`219` files, `660,046` bytes, archive `testzip=None`)  
**Previous Evaluation Preserved:** `phase7_live_multilingual_results.json` untouched; new evaluation saved separately to `phase7_1_live_multilingual_results.json`

---

## 1. Root Causes Identified in Forensics

Full forensic evidence was documented in `docs/phase-reports/PHASE_7_1_FAILURE_ANALYSIS.md`:

1. **Example F (`HAVING` vs `WHERE`, all 4 languages):** Language detection, normalization (`"show region where total sales is greater than 10000."`), and `QueryIR` (`group_by=[region]`, `having=[SUM(sales) > 10000]`, `where=None`) were already correct. Live `qwen2.5:1.5b` emitted `SELECT region FROM dataset WHERE sales > 10000;`, which `SQLValidationGate` rightly rejected, with no `HAVING` skeleton hint in `PromptBuilder` or guarded `QueryIR`-grounded `HAVING` AST alignment.
2. **Conv 1 Turn 4 (`"CSE బదులుగా ECE చూపించు."`):** `MultilingualNormalizer` rewrote `<OLD> బదులుగా <NEW>` as `"show CSE instead ECE."` rather than `"instead of CSE, show ECE."`, producing two `replace_filter` patch ops and leaving stale `'CSE'` in `semantic_hints`; live Qwen retained `'CSE'` and added ungrouped `department` alongside `AVG(marks)`, and `apply_ir_clauses_to_sql_ast` refused to synchronize `SELECT` expressions whenever `ir.aggregations` was non-empty.
3. **Conv 2 Turn 3 (`"Show Hyderabad instead."`):** `ConversationalIRUpdater` correctly preserved `COUNT(*)` while replacing `city = 'Visakhapatnam'` with `'Hyderabad'`. Live Qwen dropped `COUNT(*)` (generating `SELECT * FROM customers WHERE city = 'Hyderabad';`), `SQLValidationGate` rejected it, and `apply_ir_clauses_to_sql_ast` skipped aggregate `SELECT` alignment because of `if not ir.aggregations and not ir.group_by and not ir.having:`.

---

## 2. Implementation Changes

- **`backend/llm/prompt_builder.py`:**
  - Added explicit `having_sql_shape=SELECT <group> FROM <table> GROUP BY <group> HAVING <agg> (NEVER write WHERE ...)` guidance when `QueryIR` has `having` + `group_by`.
  - Added `PRESERVED_AGGREGATION` and `PRESERVED_GROUP_BY` cues inside `RESOLVED_CONDITIONS` during `is_follow_up` turns so Qwen retains `COUNT(*)` / `AVG(...)` across filter replacements.
  - Surfaced `SOURCE_LANGUAGE` and `NORMALIZED_QUERY` inside `build_correction_prompt()` as well as `build_prompt()`.
- **`backend/main.py`:**
  - Added guarded `_repair_having_from_query_ir(...)` (Step `7c2`): strictly runs ONLY when `QueryIR` has explicit `group_by` and `having` with `conditions is None`, no CTE/union/subquery/join, and generated SQL placed the exact `having` column/operator/threshold into `WHERE`; always revalidates via full `SQLValidationGate`. Never moves genuine row-level `WHERE` filters into `HAVING`.
  - Reconciled follow-up `semantic_hints` and `resolved_context.merged_conditions` directly from authoritative `override_ir.where` so replaced values (like `'CSE'` in `"instead of CSE, show ECE"`) cannot poison `PromptBuilder` or `SQLValidator._semantic_check`.
  - Added `detected_language`, `response_language`, `language_detection`, `multilingual_normalization`, and `localize_error(...)` to `sql_validation_failure` error responses.
- **`backend/language/multilingual_normalizer.py`:**
  - Added SOV two-argument filter replacement rules (`<OLD> (బదులుగా|బదులు|కాకుండా|baduluga|badulu|kakunda) <NEW>` → `"instead of <OLD>, show <NEW>"`) while preserving single-argument `"దానికి బదులుగా"`.
- **`backend/conversation/ir_updater.py`:**
  - Updated `ConversationalIRUpdater.apply_follow_up()` to isolate replacement targets cleanly on `"instead of <OLD>, show <NEW>"` / `"replace <OLD> with <NEW>"` / `"not <OLD>, <NEW>"` so `<OLD>` never emits a duplicate replacement op, while keeping aggregation, `GROUP BY`, `HAVING`, and unrelated filters untouched.
  - Upgraded `apply_ir_clauses_to_sql_ast()` via SQLGlot AST to reconstruct `SELECT`, `GROUP BY`, `HAVING`, `WHERE`, `ORDER BY`, and `LIMIT` cleanly for BOTH non-aggregate and aggregate/grouped `QueryIR`s.
- **`backend/intelligence/query_ir.py`:**
  - Added structural comparator `canonical_query_ir_signature()` and `are_query_irs_equivalent()`, comparing tables, join paths/predicates, projections, `distinct`, canonical commutative Boolean `WHERE` AST, date filters, aggregations, `GROUP BY`, `HAVING`, `ORDER BY`, `LIMIT`, and subqueries while ignoring non-semantic wording, language, confidence, provenance, IDs, and timestamps.
- **`backend/evaluation/evaluator.py`:**
  - Extended `EvaluationRecord` and `QueryEvaluator` with explicit metrics for all 11 requested stages (`language_detection_accuracy`, `normalization_accuracy`, `query_ir_accuracy`, `query_plan_accuracy`, `sql_syntax_validity_rate`, `schema_validity_rate`, `sql_plan_consistency_rate`, `validation_gate_acceptance_rate`, `execution_accuracy`, `strict_full_result_match_rate`, `conversational_update_accuracy`), separated per language (`en`, `te`, `mixed`, `transliterated_te`) plus macro-average, strictly enforcing that validation-rejected SQL never counts as `valid_sql` or `execution_accurate`.

---

## 3. Verification Metrics: Phase 7 Baseline vs Phase 7.1 Live Evaluation

All live runs used the **unchanged 24 Group 1 questions**, **unchanged ground-truth SQL**, **`qwen2.5:1.5b`**, **`num_ctx = 4096`**, and isolated temporary workspaces (`phase7_1_live_multilingual_results.json`, **0** FakeLLM, **0** manual SQL injections).

### Group 1 Single-Turn Multilingual Metrics (`n = 24`)

| Metric | Phase 7 Baseline | Phase 7.1 Overall / Macro | `en` (`6`) | `te` (`6`) | `mixed` (`6`) | `transliterated_te` (`6`) |
|---|---:|---:|---:|---:|---:|---:|
| **Language Detection Accuracy** | 100.0% (`24/24`) | **100.0% (`24/24`)** | 100.0% | 100.0% | 100.0% | 100.0% |
| **Normalization Accuracy** | — | **100.0% (`24/24`)** | 100.0% | 100.0% | 100.0% | 100.0% |
| **Query IR Accuracy** | — | **100.0% (`24/24`)** | 100.0% | 100.0% | 100.0% | 100.0% |
| **Cross-Language IR Equivalence** | — | **100.0% (`24/24`)** | 100.0% | 100.0% | 100.0% | 100.0% |
| **Query Plan Accuracy** | — | **100.0% (`24/24`)** | 100.0% | 100.0% | 100.0% | 100.0% |
| **SQL Syntax Validity** | — | **100.0% (`24/24`)** | 100.0% | 100.0% | 100.0% | 100.0% |
| **Schema Validity** | — | **100.0% (`24/24`)** | 100.0% | 100.0% | 100.0% | 100.0% |
| **SQL-Plan Consistency** | — | **100.0% (`24/24`)** | 100.0% | 100.0% | 100.0% | 100.0% |
| **Complete Validation-Gate Acceptance** | 83.33% (`20/24`) | **100.0% (`24/24`)** | 100.0% | 100.0% | 100.0% | 100.0% |
| **Execution Accuracy (Keyed Row Match)** | — | **83.34% macro (`20/24`)** | 66.67% | **100.0%** | 66.67% | **100.0%** |
| **Strict Full-Result Match (Unchanged GT)** | 41.66% (`10/24`) | **58.34% macro (`14/24`)** | 50.00% | **66.67%** | 50.00% | **66.67%** |
| **Example F (`HAVING SUM(sales) > 10000`)** | `0/4` | **`4/4` (1st-pass Qwen)** | Pass | Pass | Pass | Pass |
| **Avg Inference Latency (`ollama.elapsed_s`)** | `20.09s` | `24.81s` | `16.67s` | `15.74s` | `29.12s` | `37.71s` |
| **Avg Non-Eval Latency** | `7.33s` | `4.59s` | `11.38s` | `0.42s` | `3.89s` | `2.65s` |
| **Avg Prompt / Eval Tokens** | — | `621.08` / `26.21` | — | — | — | — |

### Group 2 Eight-Turn Cross-Language Conversation Comparison

| Turn | Question | Phase 7 Outcome | Phase 7.1 Live Outcome | Verified Behaviour |
|---|---|---|---|---|
| **C1-T1** | `"Show students in CSE department."` (`en`) | Pass (`3` rows) | **Pass (`3` rows)** | `WHERE department = 'CSE'` |
| **C1-T2** | `"వాళ్ళలో 80 కంటే ఎక్కువ మార్కులు వచ్చిన వాళ్ళు చూపించు."` (`te`) | Pass (`2` rows) | **Pass (`2` rows)** | Cross-lingual `add_filter` (`marks > 80`) |
| **C1-T3** | `"వాళ్ళ సగటు మార్కులు ఎంత?"` (`te`) | Pass (`87.5`) | **Pass (`87.5`)** | `set_aggregation` (`AVG(marks)`) preserving `CSE` + `> 80` |
| **C1-T4** | `"CSE బదులుగా ECE చూపించు."` (`te`) | **FAIL** | **Pass (`89.0`)** | `replace_filter` (`CSE -> ECE`), preserved `AVG(marks)` + `marks > 80` |
| **C2-T1** | `"విశాఖపట్నంలో ఉన్న కస్టమర్లను చూపించు."` (`te`) | Pass (`2` rows) | **Pass (`2` rows)** | `WHERE city = 'Visakhapatnam'` |
| **C2-T2** | `"వారిలో ఎంత మంది ఉన్నారు?"` (`te`) | Pass (`2`) | **Pass (`2`)** | `set_aggregation` (`COUNT(*)`) |
| **C2-T3** | `"Show Hyderabad instead."` (`en`) | **FAIL** | **Pass (`1`)** | `replace_filter` (`Visakhapatnam -> Hyderabad`), preserved `COUNT(*)`! |
| **C2-T4** | `"Sort them by customer_name ascending."` (`en`) | **FAIL** | **Pass (Clarification)** | Appropriately triggered `clarification_type="ambiguous_reference"` after Turn 3's scalar `COUNT(*)` |

- **Conversational Update Accuracy:** **`8 / 8` (`100.0%`)** (improved from `5 / 8` / `62.5%` in Phase 7).

---

## 4. Full Automated Test & Frontend Build Verification (Run After Final Code Edits)

- **Complete Backend Suite (`.\backend\venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v`):**  
  **322 / 322 passed** (`310` existing tests + `12` new tests in `backend/tests/test_phase7_1_multilingual_regression.py`), `0` failures, `0` errors in `316.79s`.
- **Frontend ESLint (`npm run lint`):** Exited `0` (`0` warnings/errors).
- **Frontend Production Build (`npm run build`):** Exited `0` (`vite v8.3.0`, `87` modules transformed, built in `671ms`).

---

## 5. Dataset Validation-Status Summary (`english_telugu_nl2sql.jsonl`)

The original 400-record dataset (`100` intents × `4` languages, disjoint `dev`/`test` splits of `52`/`48` intents) was preserved verbatim (`SHA-256 = 9f643164e039250f784a00e8e2502205b9177e5d674f5e8096ff0676736a0472`):

| Classification | Count | Definition / Current Scope |
|---|---:|---|
| **Automatically generated** | `400` | Deterministically instantiated across `en`, `te`, `mixed`, `transliterated_te` templates. |
| **Automatically tested** | `24` (live) + `400` (format/split integrity) | Subset covering core SQL intents executed live against isolated SQLite schemas; all `400` records schema/split-checked via `test_phase7_multilingual.py`. |
| **Human-reviewed (Fluent Telugu)** | **`0`** | **No fluent Telugu speaker review has been conducted yet.** |
| **Unvalidated (`validation_status`)** | **`400`** | All `400` records retain `"validation_status": "unvalidated"` until native Telugu speaker verification confirms grammatical naturalness, idiomatic phrasing, and semantic equivalence. |

**Requirements remaining for native Telugu linguistic review:** Fluent Telugu reviewer sign-off on naturalness/register across all 100 Telugu Unicode, mixed code-switched, and Romanized Telugu intents (`dev` + `test`), updating `validation_status` per record only after manual inspection.

---

## 6. Production Data Preservation Verification

- `backend/databases/nl_to_sql.db` SHA-256 (before & after): `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89` (**preserved, identical**)
- `backend/uploaded_datasets/` (`40` files, manifest SHA-256 `051a7f436de09c2cee77bf8eda191cb5da78944efa9fac236a6cf45ce6f3e07f`): **preserved, untouched**
- `backend/evaluation/datasets/english_telugu_nl2sql.jsonl` SHA-256: `9f643164e039250f784a00e8e2502205b9177e5d674f5e8096ff0676736a0472` (**preserved, identical**)

---

## 7. Remaining Limitations & Phase 8 Readiness

1. Small CPU model (`qwen2.5:1.5b`) occasionally omits non-grouped entity projection columns (`A-en`, `A-mixed`, `C-mixed`) or injects a sample-value filter (`E-en`), even with valid IR/plan grounding.
2. Fluent native Telugu human review of all `400` benchmark items in `english_telugu_nl2sql.jsonl` remains open before claiming a human-validated benchmark.
3. Visualization bug (`visualization_engine.py`) and UI enhancements remain deferred to their dedicated phases (Phase 8 not started).
4. **Readiness:** With `322/322` backend tests passing, `100%` IR convergence across all 4 languages, `4/4` live `HAVING` accuracy, `8/8` cross-language conversation turns passing, and strict metric separation enforced in `QueryEvaluator`, the codebase is verified ready for **Phase 8** upon user sign-off.
