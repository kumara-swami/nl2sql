# Phase 7.1 – Multilingual & Conversational Failure Analysis

**Status:** Forensic Investigation Complete (Evidence Captured Prior to Code Fixes)  
**Sources Inspected:**  
- `phase7_live_multilingual_results.json` (live `qwen2.5:1.5b` run on isolated workspaces)  
- Diagnostic pipeline traces on `Example F` and all `8` conversational turns  
- `backend/language/multilingual_normalizer.py`, `backend/intelligence/query_understanding.py`, `backend/llm/prompt_builder.py`, `backend/conversation/ir_updater.py`, `backend/sql/sql_consistency.py`, `backend/main.py`

---

## 1. Failure Summary by Layer

| Case | Failure Category | Root Cause |
|---|---|---|
| **Example F** (`en`, `te`, `mixed`, `transliterated_te`) | **Qwen Generation Failure + Missing Bounded Guarded HAVING/GROUP BY AST Alignment** | Language detection (`4/4`), normalization (`4/4`), and `QueryIR` (`group_by=[region]`, `having=[SUM(sales) > 10000]`) all succeeded identically across all 4 languages. `qwen2.5:1.5b` emitted `SELECT region FROM dataset WHERE sales > 10000;` in every language, `SQLValidationGate` rejected it, and no guarded IR-grounded `HAVING` alignment existed for single-table `HAVING` queries outside `conv_mode`. |
| **Example A** & **Example D** (`en`, `te`, `mixed`, `transliterated_te`) | **Evaluation GT Strictness vs Valid SQL** (Not Pipeline Failure) | Live Qwen generated valid SQL returning exact expected rows (`2` rows for Ex A with `WHERE department = 'CSE' AND marks > 80`; `3` rows for Ex D with `ORDER BY marks DESC LIMIT 3`). Queries selected `student_id, marks` rather than `name`; strict GT checked `name`. |
| **Example E (`en` only)** | **Qwen Sample-Value Hallucination (`en` only)** | Qwen injected `WHERE city = 'Visakhapatnam'` onto `customers JOIN orders` for `"Show customers along with their orders."`, whereas `te`, `mixed`, and `transliterated_te` all produced exact `JOIN` returning all `4` rows. |
| **Conv 1 Turn 4** (`"CSE బదులుగా ECE చూపించు."`) | **Telugu Replacement Normalization + Duplicate `delta_ir` Leaf + Missing Aggregate SELECT Alignment** | `"CSE బదులుగా ECE"` normalized as `"show CSE instead ECE."` instead of `"instead of CSE, show ECE."`, causing BOTH `'CSE'` and `'ECE'` to appear in `delta_ir`, confusing `PromptBuilder`/`Qwen` (which retained `'CSE'` and emitted `SELECT department, AVG(marks)` without `GROUP BY`), while `apply_ir_clauses_to_sql_ast` refused to sync `SELECT` when `ir.aggregations` was non-empty. |
| **Conv 2 Turn 3** (`"Show Hyderabad instead."`) | **Qwen Dropped Preserved `COUNT(*)` + `apply_ir_clauses_to_sql_ast` Skipped Aggregate SELECT Sync** | `ConversationalIRUpdater` correctly kept `COUNT(*)` while replacing `city = 'Visakhapatnam'` -> `'Hyderabad'`. However, Qwen saw `"Show Hyderabad instead."` and emitted `SELECT * FROM customers WHERE city = 'Hyderabad';`. `SQLValidationGate` correctly rejected `SELECT *`, and `apply_ir_clauses_to_sql_ast` skipped `expressions` reconstruction due to `if not ir.aggregations and not ir.group_by and not ir.having:`. |
| **Conv 2 Turn 4** (`"Sort them by customer_name ascending."`) | **Cascading Prior Turn Failure** | Because Turn 3 failed validation and did not update `DialogueState`, Turn 4 operated against Turn 2's scalar `COUNT(*)` state (`expected_row_count=1`) after failed Turn 3. |

---

## 2. Detailed Forensic Trace: Example F (All 4 Language Variants)

Every language form (`en`, `te`, `mixed`, `transliterated_te`) produced the identical, accurate `QueryIR`:

- `en`: `"Show regions where total sales exceeds 10000."` → `group_by=[dataset.region]`, `having=[SUM(dataset.sales) > 10000]`, `where=None`
- `te`: `"మొత్తం అమ్మకాలు 10000 కంటే ఎక్కువ ఉన్న ప్రాంతాలను చూపించు."` → normalized: `"show region where total sales is greater than 10000."` → `group_by=[dataset.region]`, `having=[SUM(dataset.sales) > 10000]`
- `mixed`: `"total sales 10000 కంటే ఎక్కువ ఉన్న regions చూపించు."` → normalized: `"show regions where total sales is greater than 10000."` → `group_by=[dataset.region]`, `having=[SUM(dataset.sales) > 10000]`
- `transliterated_te`: `"motham ammakalu 10000 kanna ekkuva unna pranthalu chupinchu."` → normalized: `"show region where total sales is greater than 10000."` → `group_by=[dataset.region]`, `having=[SUM(dataset.sales) > 10000]`

**SQLValidationGate Diagnostic (Observed Verbatim):**
- Model output in all 4 cases: `SELECT region FROM dataset WHERE sales > 10000;`
- Consistency gate errors:
  `["Expected GROUP BY column 'region' is missing.", "Expected HAVING clause for aggregate filter is missing."]`
- Notice `detected_language` / `response_language` were also omitted (`null`) from the `sql_validation_failure` early-return dict in `main.py`.

---

## 3. Complete Forensic Audit of All 8 Conversation Turns

### Conversation 1 (`stu_ws` — Students)
1. **Turn 1 (`en`):** `"Show students in CSE department."` -> `is_follow_up=False` -> `SELECT "dataset"."department" FROM dataset WHERE department = 'CSE'` (`3` rows) — **PASSED**.
2. **Turn 2 (`te`):** `"వాళ్ళలో 80 కంటే ఎక్కువ మార్కులు వచ్చిన వాళ్ళు చూపించు."` -> `detected_language="te"`, `is_follow_up=True` -> added `marks > 80` to `department = 'CSE'` -> `2` rows — **PASSED**.
3. **Turn 3 (`te`):** `"వాళ్ళ సగటు మార్కులు ఎంత?"` -> `detected_language="te"`, `is_follow_up=True` -> added `AVG(marks)` over preserved `WHERE department = 'CSE' AND marks > 80` -> `1` row (`87.5`) — **PASSED**.
4. **Turn 4 (`te`):** `"CSE బదులుగా ECE చూపించు."` -> normalized to `"show CSE instead ECE."` -> `FollowUpClassifier` detected `['replace_filter']`, `IRUpdater` produced TWO `replace_filter` patch ops (`CSE -> CSE`, `CSE -> ECE`) and preserved `AVG(marks)`. Qwen still emitted `'CSE'` AND extra ungrouped `department` in `SELECT`; validation rejected the query (`80.69s`) — **FAILED**.

### Conversation 2 (`ecom_ws` — Customers)
1. **Turn 1 (`te`):** `"విశాఖపట్నంలో ఉన్న కస్టమర్లను చూపించు."` -> `detected_language="te"`, `is_follow_up=False` -> `SELECT * FROM customers WHERE city = 'Visakhapatnam'` (`2` rows) — **PASSED**.
2. **Turn 2 (`te`):** `"వారిలో ఎంత మంది ఉన్నారు?"` -> `detected_language="te"`, `is_follow_up=True` -> `SELECT COUNT(*) FROM customers WHERE city = 'Visakhapatnam'` (`1` row, value `2`) — **PASSED**.
3. **Turn 3 (`en`):** `"Show Hyderabad instead."` -> `detected_language="en"`, `is_follow_up=True`. `IRUpdater` accurately replaced `city = 'Visakhapatnam'` with `'Hyderabad'` while preserving `aggregations=[COUNT(*)]`. However, `qwen2.5:1.5b` generated `SELECT * FROM customers WHERE city = 'Hyderabad';` (dropping `COUNT(*)`). Validation rejected `SELECT *`, and `apply_ir_clauses_to_sql_ast` refused to update `SELECT` because `ir.aggregations` was non-empty — **FAILED**.
4. **Turn 4 (`en`):** `"Sort them by customer_name ascending."` -> Failed downstream (`generated_sql=None`, `7.43s`) because Turn 3 did not commit `'Hyderabad'` / un-aggregated rows cleanly — **FAILED (cascade from Turn 3)**.

---

## 4. Prioritized Corrective Actions for Tasks B–G

1. **Task B (`HAVING` Prompt & Guarded AST Alignment):** Strengthen explicit `HAVING` instruction in `PromptBuilder` (showing explicit `GROUP BY col HAVING AGG(target) op val` shape when `having_items` is non-empty) + add a strictly guarded `QueryIR`-grounded `HAVING`/`GROUP BY` AST repair in `main.py` ONLY when `ir.having` and `ir.group_by` exist, `ir.where` does not contain the threshold, and generated SQL placed the same threshold column/value into `WHERE` (`WHERE col op val` -> `GROUP BY ... HAVING AGG(col) op val`). Always revalidate via full `SQLValidationGate`. Also populate `detected_language` and `response_language` on validation-failure responses.
2. **Task C (Telugu Filter Replacement):** Rewrite `<OLD> (బదులుగా|కాకుండా|baduluga|kakunda) <NEW>` in `MultilingualNormalizer` to `"instead of <OLD>, show <NEW>"`; teach `FollowUpClassifier` and `ConversationalIRUpdater` to recognize Telugu/English two-argument replacements cleanly so only `<NEW>` is extracted and replaces `<OLD>` in a single `replace_filter` patch op, with ambiguity clarification when multiple active filters match.
3. **Task D (Preserve Aggregations & Sync AST Safely):** Keep `IRUpdater`'s filter-replacement behavior (already preserves `COUNT(*)`/`AVG`/`SUM`/`GROUP BY`), add an explicit follow-up preservation rule in `PromptBuilder` when `is_follow_up` + `aggregations` are active (`NEVER drop preserved COUNT/SUM/AVG/MIN/MAX/GROUP BY`), and upgrade `apply_ir_clauses_to_sql_ast` to synchronize `SELECT` (aggregates + `GROUP BY` columns), `GROUP BY`, `HAVING`, `WHERE`, `ORDER BY`, and `LIMIT` cleanly when valid single-SELECT AST reconstruction is supported by `QueryIR`.
4. **Task F & G (`query_ir_equivalence` & Full Separated Metrics):** Add structural `QueryIR` equivalence comparison and separate all 11 Phase 7.1 metrics cleanly in `backend/evaluation/evaluator.py`.
