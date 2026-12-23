# Phase 10 — Custom English–Telugu Dataset Quality Audit

**Source File (UNMODIFIED):** `backend/evaluation/datasets/english_telugu_nl2sql.jsonl`  
**SHA-256:** `9f643164e039250f784a00e8e2502205b9177e5d674f5e8096ff0676736a0472`  
**Machine-Readable Audit Artifact:** `research/phase10/artifacts/dataset_quality_audit.json`  
**Audit Tool:** `research/phase10/dataset_audit.py`

> **Integrity Notice:** No source records were edited, deleted, or marked `human_validated`.

---

## 1. Corpus Overview

- **Total records:** `400` (`400` unique IDs, `0` duplicate IDs)
- **Canonical intents:** `100` (every intent has all `4` languages: `en`, `te`, `mixed`, `transliterated_te`; `0` incomplete intent groups)
- **SQL consistency inside intent groups:** `0` `sql_divergent_intents`
- **Existing split integrity:** `dev=52` intents (`208` records), `test=48` intents (`192` records), **`0` cross-split leakage (`leakage_free: true`)**
- **Validation status:** **`unvalidated`: `400 / 400`** (`0` human-reviewed)
- **Near-duplicate English pairs (Jaccard ≥ 0.90 across distinct intents):** `0`
- **Schema distribution:** `students` (`144`), `ecommerce` (`68`), `employees` (`56`), `regional_sales` (`56`), `customers` (`24`), `products` (`24`), `conversational` (`20`), `patients` (`8`)
- **SQL structural coverage:** `has_agg=120`, `has_order_by=96`, `has_group_by=88`, `has_limit=48`, `has_join=20`, `has_having=24`
- **Categories (`18`):** `filter_numeric` (`64`), `ranking_top_n` (`48`), `grouped_count` (`32`), `count_city` (`24`), `filter_city` (`24`), `having_filter` (`24`), `sort_asc` (`24`), `sort_desc` (`24`), `conversational_followup` (`20`), `multi_table_join` (`20`), `between_range` (`16`), `distinct_values` (`16`), `null_check` (`16`), `or_filter` (`16`), `grouped_avg` (`12`), `grouped_max` (`8`), `grouped_sum` (`8`), `grouped_min` (`4`).

---

## 2. Issues Detected (`36` Total Issue Entries)

| Issue Type | Severity | Count | Affected Record ID(s) | Reason / Action Required |
|---|---|---:|---|---|
| **`invalid_sql`** | **Critical** | `12` | `intent_098_{en,te,mixed,transliterated_te}` | `expected_sql` is clause fragment `ORDER BY metric DESC` (unparseable standalone SQL). Needs prior-turn context binding for conversational evaluation. |
| **`invalid_sql`** | **Critical** | `4` *(incl. above 12)* | `intent_099_{en,te,mixed,transliterated_te}` | `expected_sql` is clause fragment `WHERE city = 'Hyderabad'`. Needs prior-turn context binding. |
| **`invalid_sql`** | **Critical** | `4` *(incl. above 12)* | `intent_100_{en,te,mixed,transliterated_te}` | `expected_sql` is non-SQL directive `REMOVE FILTER marks`. Needs prior-turn QueryIR/SQL representation. |
| **`schema_table_mismatch`** | **High** | `8` | `intent_096_{en,te,mixed,transliterated_te}`, `intent_097_{en,te,mixed,transliterated_te}` | `expected_sql` references pseudo-table `previous_scope` rather than a real table in `conversational` (`customers`, `students`). |
| **`language_tag_mismatch`** | Medium | `1` | `intent_096_mixed` | Tagged `mixed` (English–Telugu) but contains Telugu Unicode **only** (`has_telugu=True`, `has_latin=False`). |
| **`duplicate_question`** | Medium | `4` groups (`16` rows) | `intent_030`, `intent_032`, `intent_034`, `intent_036` (all `4` languages) | Identical text: `"how many records for each department in employees?"` (and exact duplicates in `te`, `mixed`, `transliterated_te`). |
| **`duplicate_question`** | Medium | `4` groups (`8` rows) | `intent_038`, `intent_040` (all `4` languages) | Identical text: `"how many records for each department in students?"` (and exact duplicates in `te`, `mixed`, `transliterated_te`). |
| **`duplicate_question`** | Medium | `4` groups (`8` rows) | `intent_042`, `intent_044` (all `4` languages) | Identical text: `"how many records for each region in regional_sales?"` (and exact duplicates in `te`, `mixed`, `transliterated_te`). |
| **`missing_expected_results`** | Medium | Dataset-wide (`400/400`) | All records | No pre-computed `expected_rows` / `expected_result` stored; requires deterministic test SQLite DBs + independent verification. |
| **`missing_conversation_ref`** | Medium | Dataset-wide (`20/20` follow-ups) | `intent_096`–`intent_100` (all `4` langs) | Follow-up records lack explicit `conversation_id` / prior turn SQL state. |
| **`missing_ambiguity_metadata`** | Low | Dataset-wide (`400/400`) | All records | No `ambiguity` or `requires_clarification` label present. |

*(Breakdown matches `dataset_quality_audit.json`: `critical=12`, `high=8`, `medium=15`, `low=1` = `36` total entries.)*

---

## 3. Derived Versioned Split (Source File Untouched)

Because the original `dev`/`test` split (`52`/`48` intents) already had zero leakage, it is retained for reference. In addition, a **grouped, stratified 70/30 derived split** (`seed=42`, keeping all 4 language variants of each `intent_id` together) was exported under `research/phase10/derived_splits/`:

- `english_telugu_dev_70.jsonl`: **`70` intents (`280` records)**, SHA-256 `b639daf6a64bf6118d69cc4d2a8b725691d8d19ca338bb65e58aba79e0e635d9`
- `english_telugu_test_30.jsonl`: **`30` intents (`120` records)**, SHA-256 `7824c8aafdd17371298b3cabc44b4f6dff6726313aced1bd5541ee00c5e45bfb`
- `split_manifest.json`: `split_hash = 9e96ad7fd8ca517d1795053b888a4d91f288f37d47663c542302975d7ef5243a`

*Important:* Final held-out accuracy numbers must **NOT** be reported on these records until independent human validation is completed and the `intent_030..044` duplicates and `intent_096..100` follow-up fragments are adjudicated.
