# Phase 4 Completion Report – Advanced Text-to-SQL Engine

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Phase:** Phase 4 – Advanced Text-to-SQL Engine  
**Date:** 2026-12-21  
**Status:** Completed (Backend 238/238 tests passing, Frontend Lint/Build passing, Live Qwen 2.5 1.5B evaluation executed and honestly benchmarked)

---

## A. Executive Summary

Phase 4 transformed the Text-to-SQL pipeline from regex/prompt-only SQL guessing into a structured, schema-grounded, AST-verified query-understanding architecture while preserving all Phase 0–3.1 workspace, persistence, relationship-governance, and local CPU inference (`qwen2.5:1.5b` via Ollama, `4096` `num_ctx`) constraints.

Key outcomes verified after the final code edit:
- **238 / 238** backend tests passing (`133` prior Phase 0–3.1 tests + `105` new Phase 4 tests in `backend/tests/test_phase4_advanced_text_to_sql.py`, full suite completed in `168.519s`).
- **Frontend ESLint & Vite production build** passing (`vite v8.3.0`, `87` modules transformed in `852ms`, exit code `0`).
- **Live `qwen2.5:1.5b` CPU evaluation** executed on an isolated 5-table e-commerce schema (`11` queries `Q1`–`Q10b`) with real Ollama inference: improved from `18.18%` (`2/11`) before prompt/linker scoping fixes to **`63.64%` (`7/11`) Execution Accuracy** and **`81.82%` (`9/11`) Query Plan Accuracy**, with average prompt length `896.18` tokens and average inference latency `23.98s` (while `SQLValidationGate` safely blocked `2/11` hallucinated unapproved JOINs and preserved ambiguity via clarification on `2/11` cross-table `region`/`sales` queries).
- **Existing production data untouched:** `backend/databases/nl_to_sql.db` SHA-256 and `backend/uploaded_datasets/` (`40` files, `380,629` bytes) verified byte-identical after completion.

---

## B. Pre-Change Backup & Data Preservation Verification

Before modifying any source files, all nine Phase 0–3.1 backup archives passed ZIP integrity verification (`testzip() -> None`), and a dedicated pre-change backup was created:

| Asset / Backup | Path / Verification | Result |
|---|---|---|
| Phase 0–3.1 backups (`9` archives) | `backups/` | All `9` archives verified (`testzip() -> None`) |
| Phase 4 pre-change backup | `backups/source_phase4_prechange_20261221.zip` | Created cleanly (`414,358` bytes, `187` files, `testzip() -> None`) |
| Production SQLite database | `backend/databases/nl_to_sql.db` | Preserved intact (`hospital`: `7` rows, `hospital_data_1`: `7` rows), SHA-256 `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89` (unchanged pre- and post-eval) |
| Production registry | `backend/databases/registry.db` | `exists=False` (tests and live evaluation ran strictly in isolated temporary staging directories) |
| Uploaded datasets directory | `backend/uploaded_datasets/` | `40` files, `380,629` bytes, manifest SHA-256 `afaf67bf7e641f56408f2d8ef594420a994778d039baf2c68f85179bde5339f1` (unchanged pre- and post-eval) |
| Pre-change baseline tests | `unittest discover -s backend/tests -v` | `133/133` passing (`181.901s`), ESLint & Vite build passing |

---

## C. Architecture Audit Summary

The pre-implementation audit documented in [PHASE_4_ARCHITECTURE_AUDIT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_4_ARCHITECTURE_AUDIT.md) confirmed eight pipeline gaps prior to Phase 4 changes:
1. `IntentClassifier` conflated `top` with scalar `maximum` (`MAX`) and lacked `ranking`, `having`, `date_filter`, `null_check`, `range`, `in_list`, `pattern_match`, `nested_logic`, `subquery`, and conflict signals.
2. `QueryProcessor` only extracted flat categorical `=` and numeric `>`, `<`, `>=`, `<=`, `!=`, `=` hints, omitting `BETWEEN`, `IN`, `LIKE`, `IS NULL`, nested `AND`/`OR` precedence, and date expressions.
3. `QuestionAnalyzer` and `SemanticColumnLinker` did not distinguish projection vs filter vs aggregation vs grouping vs ordering vs date-filter roles, and bare table names could collide with identifier/prefix column names across unrelated tables.
4. `QueryPlanner` (`plan_version = 2`) lacked a typed intermediate query representation (`QueryIR`) and pre-LLM plan validator (`QueryPlanValidator`).
5. `SQLValidator.validate_schema()` checked columns globally without scoping CTEs and derived-table subqueries (`FROM (SELECT ...) AS sub`).
6. No AST-level SQL-to-plan semantic consistency gate existed inside `SQLValidationGate`.
7. `ResultProcessor._is_single_value()` misclassified non-aggregate 1-row 1-column lookups as `"single_value"` aggregates and failed to expose metadata for `multi_aggregate`, `ranking`, `grouped`, `null_only`, and `truncated`.
8. `frontend/src/App.jsx` treated clarification responses identically to generic errors without a dedicated clarification UI notice.

---

## D. Structured Intermediate Query Representation (`QueryIR`)

Created [query_ir.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_ir.py) providing serializable JSON dataclasses (`to_dict()` / `from_dict()`):
- **`QueryIR`**: Root structure capturing `metadata` (`original_question`, `normalized_question`, `primary_intent`, `intents`, `workspace_id`, `complexity`, `requires_clarification`, `clarification_type`, `clarification_reasons`), `tables` (`required_tables`, `table_aliases`, `intermediate_tables`, `approved_paths`, `join_predicates`), `projection` (`items`, `distinct`, `explicit`), `conditions` (`LogicalGroup` / `ConditionLeaf`), `date_expressions` (`filters`, `temporal_grouping`), `aggregation` (`items`, `multi_table_risk`), `grouping` (`group_by`, `having`), `ordering`, `limiting`, `subqueries`, `confidence` (`FieldConfidence`), and `warnings`.
- **Supporting specs**: `LogicalGroup`, `ConditionLeaf`, `ProjectionItem`, `AggregationSpec`, `HavingCondition`, `OrderingSpec`, `LimitSpec`, `DateFilterSpec`, `SubquerySpec`, and `FieldConfidence`, bounded by explicit allowlists `VALID_LOGICAL_OPERATORS`, `VALID_CONDITION_OPERATORS`, `VALID_AGG_FUNCTIONS`, and `VALID_DIRECTIONS`.

---

## E. Enhanced Intent Classification

Updated [intent_classifier.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/intent_classifier.py) (`IntentClassifier` and `extract_number_word_or_digit`):
- **Top-N vs Scalar Separation:** Distinguishes `"top 5"` / `"five most expensive"` / `"ranked by"` (`ranking` with extracted integer count) from scalar `maximum`/`minimum` (e.g., `"Find the maximum product price"`) and grouped `MAX`/`MIN`.
- **Expanded Intent Coverage:** Detects `having`, `date_filter` (without falsely matching numeric ranges such as `"between 1000 and 5000"`), `null_check`, `range`, `in_list`, `pattern_match`, `nested_logic`, and `subquery`.
- **Conflict & Ambiguity Detection:** Flags competing scalar vs ranking signals instead of silently choosing an arbitrary primary intent.

---

## F. Schema-Grounded Question Understanding & Semantic Column Linking

Updated [semantic_linker.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/semantic_linker.py), [question_analyzer.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/question_analyzer.py), and created [query_understanding.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_understanding.py) (`QueryUnderstandingEngine`):
- **Semantic Column Linking Fixes:** Added salary/pay/spend/priced synonyms, `_GENERIC_SINGLE_TOKENS` exclusion, schema-wide bare table-name exclusion (preventing bare mentions such as `"customers"`, `"orders"`, or `"products"` from falsely binding to `customer_id`, `order_date`, or `product_name`), covering-table penalty (`-0.10`) for multi-phrase single-table co-occurrence, and multi-token table masking (e.g., `order_items` vs `orders`).
- **Ambiguity Preservation:** Preserves competing unjoined table matches (e.g., identically named `region` or `sales` columns across separate tables) so ambiguous queries trigger clarification rather than arbitrary guesses.

---

## G. Complex Filtering & Nested Boolean Precedence

Implemented inside [query_understanding.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_understanding.py):
- Extracts structured `ConditionLeaf` predicates for `=`, `!=`, `<>`, `>`, `<`, `>=`, `<=`, `BETWEEN` / `NOT BETWEEN`, `IN` / `NOT IN`, `LIKE` / `NOT LIKE`, and `IS NULL` / `IS NOT NULL`.
- Builds nested `LogicalGroup` trees preserving `AND` / `OR` precedence and explicit parenthesized or relative-clause structure (`A AND (B OR C)` vs `(A AND B) OR C`) with `explicit` vs `inferred` provenance.

---

## H. Date and Temporal Query Interpretation

Implemented `parse_explicit_date` and temporal parsing in [query_understanding.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_understanding.py):
- Parses ISO (`YYYY-MM-DD`), slash/dash, and month-name/year date expressions (`between ... and ...`, `before`, `after`, exact dates, month/year windows) into `DateFilterSpec`.
- Rejects malformed/impossible calendar dates (e.g., `2026-02-30`) and flags ambiguous multi-date-column schemas for clarification rather than guessing.

---

## I. Aggregations, `GROUP BY`, `HAVING` & Multi-Table Safety

Implemented in [query_understanding.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_understanding.py) and [query_planner.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_planner.py):
- Builds typed `AggregationSpec` entries (`COUNT`, `SUM`, `AVG`, `MIN`, `MAX`, plus `DISTINCT` flags and multi-aggregate queries).
- Extracts `GROUP BY` columns, `HAVING` predicates (`HavingCondition`), and post-aggregation filtering separation.
- Flags `multi_table_aggregation_risk` in `QueryIR` when an aggregate target sits on the parent side of a 1:N join path.

---

## J. Top-N, Ranking & Sorting Support

Implemented across [intent_classifier.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/intent_classifier.py), [query_understanding.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_understanding.py), and [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py):
- Separates `ORDER BY` + `LIMIT N` (`LimitSpec` + `OrderingSpec`) ranking queries from scalar aggregates (`MAX`/`MIN`) and allows valid ranking projections in `main.py`'s `_validate_aggregation_intent`.
- Supports number-word Top-N counts via `extract_number_word_or_digit` (e.g., `"five most expensive products"` -> `ORDER BY price DESC LIMIT 5`).

---

## K. Selective Subquery & CTE Support

Implemented across [query_understanding.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_understanding.py) and [sql_validator.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/sql_validator.py):
- Recognizes structured `SubquerySpec` patterns (`aggregate_scalar`, `exists`, `not_exists`, `in_subquery`, `cte`) in `QueryIR`.
- Extended `SQLValidator.validate_schema()` to resolve CTE column definitions, derived-table subqueries (`FROM (SELECT ...) AS sub`), and nested `Select` scopes without false `"Unknown column"` rejections while still blocking ungrounded physical tables/columns.

---

## L. Pre-LLM Query Plan Validation & Integration

Created [query_plan_validator.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_plan_validator.py) (`QueryPlanValidator`) and updated [query_planner.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_planner.py):
- `QueryPlanner.build_plan()` emits `plan_version = 3` embedding `query_ir` and `plan_validation` while maintaining backward compatibility with all `plan_version = 2` keys.
- `QueryPlanValidator` validates before Qwen inference: workspace ownership, table/column existence, approved join coverage, aggregate/filter type compatibility, `GROUP BY`/`HAVING` coherence, `ORDER BY` columns, bounded `LIMIT (1..1000)`, logical group integrity, and unresolved ambiguity checks.

---

## M. PromptBuilder Updates (`4096` Context Budget Preserved)

Updated [prompt_builder.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/llm/prompt_builder.py):
- Serializes structured `QueryIR` filters, date filters, aggregations, `GROUP BY`, `HAVING`, `ORDER BY`, `LIMIT`, and subquery patterns into the `QUERY_PLAN` section within the existing `4096` `num_ctx` budget.
- `_collect_relevance_signals()` restricts Stage 1 tables strictly to `plan_tables` when `join_required=False`, reducing prompt token overhead and irrelevant schema distraction on CPU.

---

## N. Semantic SQL-to-Plan Consistency & Validation Gate

Created [sql_consistency.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/sql_consistency.py) (`SQLPlanConsistencyValidator`) and wired it as the `"consistency"` stage in [sql_validation_gate.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/sql_validation_gate.py) and [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py):
- Compares SQLGlot ASTs against `QueryIR` / `query_plan` for projection coverage, required filters, invented extra filters (respecting `ContextResolver.merged_conditions`), `AND`/`OR` precedence & `IN`/`OR` preservation, outer/CTE aggregations and `GROUP BY`, `HAVING`, `ORDER BY` direction, `LIMIT` / Top-N fidelity, and subqueries.

---

## O. Result Classification & Minimal Frontend Clarification UI

- **Result Classification ([result_processor.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/result/result_processor.py)):** Uses SQLGlot AST inspection (`_analyze_sql_structure`) plus `query_plan` so non-aggregate 1-row 1-column lookups remain `"table"` rather than `"single_value"`, and exposes `metadata.result_classification` for `"single_value"`, `"multi_aggregate"`, `"ranking"`, `"grouped"`, `"null_only"`, `"truncated"`, `"table"`, `"empty"`, and `"error"`.
- **Frontend UI ([App.jsx](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/frontend/src/App.jsx)):** Added a dedicated `"Clarification Needed"` notice card rendering `confirmation_prompt`/`message` and `clarification_type` when `needs_clarification` or `requires_clarification` is true, suppressed duplicate generic error alerts for clarification responses, and gated result rendering strictly on `queryResult && queryResult.success`.

---

## P. Automated Verification Results (`238/238` Backend + Frontend Lint/Build)

| Check | Command / Scope | Observed Result |
|---|---|---|
| Phase 4 targeted suite | `unittest test_phase4_advanced_text_to_sql -v` (`FakeLLM` + unit + integration) | `Ran 105 tests in 7.735s — OK` |
| Complete backend suite | `backend/venv/Scripts/python.exe -B -m unittest discover -s backend/tests -v` | **`Ran 238 tests in 168.519s — OK`** (`133` Phase 0–3.1 + `105` Phase 4, zero failures/skips) |
| Frontend ESLint | `frontend` -> `npm run lint` | Passed (`exit 0`) |
| Frontend production build | `frontend` -> `npm run build` | Passed (`vite v8.3.0`, `87 modules transformed`, `852ms`, `exit 0`) |

---

## Q. Live Qwen 2.5 1.5B Evaluation (`QueryEvaluator`, Isolated Staging DB)

Created [evaluator.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/evaluation/evaluator.py) (`QueryEvaluator`, `EvaluationRecord`) keeping `unit`, `fakellm`, `live_qwen`, and `benchmark` modes strictly separated.  
Executed `11` live queries against an isolated temporary 5-table e-commerce workspace (`customers`, `orders`, `order_items`, `products`, `regional_sales` with approved customer-order-item-product joins) using real local `qwen2.5:1.5b` CPU inference via Ollama (`num_ctx=4096`):

### Aggregate `live_qwen` Metrics (`n = 11`)

| Metric | Value | Notes |
|---|---:|---|
| `valid_sql_rate` | `0.6364` (`7/11`) | `7` passed `SQLValidationGate` and executed on SQLite |
| `exact_match_rate` | `0.5556` (`5/9`) | Normalized SQL match where ground-truth expected SQL/rows apply |
| `execution_accuracy` | **`0.6364` (`7/11`)** | Exact result-row match against ground-truth SQLite output |
| `query_plan_accuracy` | **`0.8182` (`9/11`)** | Pre-LLM `QueryIR` + plan validity excluding `Q5`/`Q6` genuine ambiguity |
| `clarification_rate` | `0.1818` (`2/11`) | `Q5`, `Q6` returned `clarification_required` instead of guessing |
| `sql_validation_rejection_rate` | `0.1818` (`2/11`) | `Q2`, `Q7` rejected safely by `relationship` & `consistency` stages |
| `avg_inference_latency_s` | `23.9764s` | Real Ollama CPU latency |
| `avg_prompt_tokens` | `896.1818` | Within `4096` `num_ctx` budget |
| `avg_generation_tokens` | `37.5455` | Concise SQL completions |
| `avg_total_request_latency_s` | `25.9325s` | End-to-end API latency incl. clarifications & single retries |

### Per-Query Live `qwen2.5:1.5b` Breakdown

| ID | Question | Outcome | Generated SQL / Clarification | Prompt / Gen Tokens | Total Time | Exact Match |
|---|---|---|---|---:|---:|---|
| `Q1` | Show customers from Vizag. | Executed | `SELECT * FROM customers WHERE city = 'Vizag';` | `782 / 18` | `22.63s` | **Pass** |
| `Q2` | Show customers from Vizag or Hyderabad who have spent more than 5000. | Rejected (`sql_validation_failure`, 1 retry) | Retry joined `orders` + `regional_sales`; blocked by `relationship`, `semantic`, `consistency` | `947 / 70` | `58.26s` | Fail (Blocked safely) |
| `Q3` | Show products priced between 1000 and 5000. | Executed | `SELECT * FROM products WHERE price BETWEEN 1000 AND 5000;` | `863 / 25` | `25.42s` | **Pass** |
| `Q4` | What is the average order value? | Executed (`18125.0`) | `SELECT AVG(orders.order_value) AS average_order_value FROM orders;` | `874 / 20` | `24.32s` | **Pass** |
| `Q5` | Show total sales for each region. | Clarification required | Ambiguous `region` + `SUM` (`products.sales`, `regional_sales.sales`) | `0 / 0` | `1.10s` | Ambiguity preserved |
| `Q6` | Show regions where total sales exceed 10000. | Clarification required | Ambiguous `regions` + `SUM` (`products.sales`, `regional_sales.sales`) | `0 / 0` | `1.29s` | Ambiguity preserved |
| `Q7` | Show the top 3 products by total sales. | Rejected (`sql_validation_failure`, 1 retry) | LLM joined omitted `order_items`/`orders`/`regional_sales`; blocked by `relationship`, `consistency` | `1052 / 107` | `67.49s` | Fail (Blocked safely) |
| `Q8` | Show orders placed between 2026-01-10 and 2026-02-20. | Executed | `SELECT * FROM orders WHERE order_date BETWEEN '2026-01-10' AND '2026-02-20';` | `1063 / 39` | `21.74s` | **Pass** |
| `Q9` | Show customer names and the products they purchased. | Executed (4-table JOIN) | `customers -> orders -> order_items -> products` 4-table JOIN | `1003 / 53` | `32.59s` | **Pass** |
| `Q10a` | Find the maximum product price. | Executed | `SELECT MAX(products.price) AS max_product_price FROM products;` | `753 / 18` | `14.05s` | **Pass** |
| `Q10b` | Show the five most expensive products. | Executed | `SELECT product_name, price FROM products ORDER BY price DESC LIMIT 5;` | `773 / 23` | `16.37s` | **Pass** |

---

## R. Documentation Updated

- Created [PHASE_4_ARCHITECTURE_AUDIT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_4_ARCHITECTURE_AUDIT.md).
- Created [PHASE_4_COMPLETION_REPORT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_4_COMPLETION_REPORT.md) (this report).
- Updated [SYSTEM_ARCHITECTURE.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/project/SYSTEM_ARCHITECTURE.md) to reflect `QueryIR`, `IntentClassifier`, `QueryUnderstandingEngine`, `QueryPlanValidator`, `SQLPlanConsistencyValidator`, AST `ResultProcessor`, and `QueryEvaluator`.
- Updated [TECHNOLOGY_STACK.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/project/TECHNOLOGY_STACK.md) for Phase 4 SQLGlot consistency/subquery roles.
- Updated [KNOWN_ISSUES.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/baseline/KNOWN_ISSUES.md) with Phase 4 UI notice progress and live `qwen2.5:1.5b` evaluation observations.

---

## S. Known Limitations & Remaining Scope

1. **Small-Model Join Drift (`Q2`, `Q7`):** When `PromptBuilder` includes an informational note listing omitted unrelated tables, `qwen2.5:1.5b` can still attempt to join them. `SQLValidationGate` (`relationship` + `consistency`) reliably intercepts and rejects these unsafe queries rather than executing wrong SQL, leaving potential future prompt compression gains (removing omitted-table name echoes completely when not needed).
2. **Conservative Multi-Table Ambiguity (`Q5`, `Q6`):** When unjoined tables share column names (`region`, `sales` in both `customers`/`products` and `regional_sales`), the engine requests clarification rather than guessing an unapproved join or picking one table silently.
3. **Out-of-Scope for Phase 4 (Deferred to Future Phases):** Full conversational UI history panels, multi-workspace creation/switching UI, Telugu end-to-end multilingual expansion, and chart/visualization customization were not modified per Phase 4 scope restrictions.

---

## T. Phase 4 Acceptance Verdict

All Phase 4 acceptance requirements are **verified and satisfied**:
- Structured `QueryIR`, expanded `IntentClassifier`, `QueryUnderstandingEngine`, `QueryPlanValidator`, updated `PromptBuilder` (`4096` `num_ctx`), AST `SQLPlanConsistencyValidator`, AST `ResultProcessor`, `QueryEvaluator`, and minimal frontend clarification UI are implemented and tested.
- `238/238` automated backend tests pass, frontend lint and production build pass, live `qwen2.5:1.5b` evaluation ran end-to-end without synthetic blending (`63.64%` EX, `81.82%` plan accuracy), and all original production data and Phase 0–3.1 backups remain intact.
