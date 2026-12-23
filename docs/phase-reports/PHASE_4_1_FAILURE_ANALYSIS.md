# Phase 4.1 Failure Analysis – Q2, Q5, Q6, and Q7 Root Causes

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Phase:** Phase 4.1 – Live Query Accuracy and Semantic Planning Stabilization  
**Date:** 2026-12-21  
**Baseline Evidence Inspected:** `phase4_live_qwen_eval.py`, `phase4_live_qwen_results.json`, live trace reproduction `phase4_1_failure_diag.json`, and backend source modules prior to any Phase 4.1 code edits.

---

## 1. Pre-Analysis Evaluation Baseline Summary

Against the isolated 5-table e-commerce schema (`customers`, `products`, `orders`, `order_items`, `regional_sales`) with declared FKs (`orders.customer_id -> customers.customer_id`, `order_items.order_id -> orders.order_id`, `order_items.product_id -> products.product_id`), local `qwen2.5:1.5b` (Ollama CPU, `num_ctx=4096`) scored:

- **Passing (7/11):** `Q1`, `Q3`, `Q4`, `Q8`, `Q9`, `Q10a`, `Q10b`
- **Unsuccessful (4/11):** `Q2` (validation rejection on retry), `Q5` (false clarification), `Q6` (false clarification), `Q7` (validation rejection on retry)

---

## 2. Detailed Forensic Analysis of the Four Failed Queries

### Case 1: Q2 – Nested Filtering Query

| Forensic Field | Observed Value / Evidence |
|---|---|
| 1. Original question | `Show customers from Vizag or Hyderabad who have spent more than 5000.` |
| 2. Reference SQL | `SELECT * FROM customers WHERE (city = 'Vizag' OR city = 'Hyderabad') AND total_spent > 5000` |
| 3. Expected result | `[Ravi (id=1, Vizag, 8200.0), Priya (id=2, Hyderabad, 6400.0)]` |
| 4. Detected intent | `primary_intent="filter"`, `intents=["filter", "nested_logic"]` |
| 5. Semantic linker candidates | `vizag -> customers.city (0.78, sample_value_match)`, `spent -> customers.total_spent (0.75, token_similarity)` |
| 6. Query IR | Single-table `customers`, nested `AND(OR(city='Vizag', city='Hyderabad'), total_spent > 5000)` |
| 7. Required tables | `["customers"]`, `join.required_or_likely = False`, `intermediate_tables = []` |
| 8. Selected columns | `customers.city`, `customers.total_spent` |
| 9. Filter conditions | `semantic_hints`: `customers.city='Vizag'`, `customers.city='Hyderabad'` (`total_spent > 5000` absent from legacy `QueryProcessor`, present in `QueryIR`) |
| 10. Aggregation spec | None (`[]`) |
| 11. Grouping / HAVING | None (`[]`, `[]`) |
| 12. Approved relationship paths | `[]` (`status="not_required"`), though `join.relationship_candidates` still listed `orders -> customers` and `customers <-> regional_sales` |
| 13. Query-plan validation | `valid=True`, `requires_clarification=False`, `errors=[]` |
| 14. Generated prompt | `2,680` chars (`~766` est. tokens; live `prompt_eval_count=947` on retry). `SCHEMA:` **erroneously included** `TABLE: orders`, `TABLE: regional_sales`, and `- customers.region = regional_sales.region (candidate)` plus omitted `structured_filters` (JSON > 450-char cutoff)! |
| 15. Actual Qwen output | `SELECT customers.customer_id, customers.customer_name, customers.total_spent FROM customers JOIN orders ON customers.customer_id = orders.customer_id JOIN regional_sales ON customers.region = regional_sales.region WHERE customers.city IN ('Vizag', 'Hyderabad') AND customers.total_spent > 5000;` |
| 16. SQL AST summary | `Select` with 2 `Join`s (`orders`, `regional_sales`) and `Where(And(In(city, ['Vizag', 'Hyderabad']), GT(total_spent, 5000)))` |
| 17. Validation stage results | `syntax=True`, `schema=True`, `read_only=True`, `projection=True`, `aggregation=True`, **`relationship=False`**, **`semantic=False`**, **`consistency=False`** |
| 18. Execution / response | `http_status=200`, `success=False`, `error_category="sql_validation_failure"`, `retry_count=1`, `total_request_s=58.259s` |
| 19. Root causes | **(1) Prompt construction failure (`PromptBuilder._collect_relevance_signals`):** lines 156–176 pulled `orders` and `regional_sales` from `join.relationship_candidates` into `plan_tables` even when `join.required_or_likely=False`, exposing unrequested tables and relationships to the 1.5B LLM; additionally `structured_conditions` JSON (`>450` chars) was dropped from `QUERY_PLAN:`. **(2) Semantic & AST consistency false rejection (`SQLValidator.validate_semantic_constraints` & `SQLPlanConsistencyValidator`):** valid `customers.city IN ('Vizag', 'Hyderabad')` equivalent SQL fails both `semantic` (`"Required condition is missing... city = Vizag"`) and `consistency` (`"Missing or mismatched filter condition: city =."`), forcing unnecessary retry where Qwen drifted into unsupported JOINs, which **`relationship`** validation rightly rejected. |

---

### Case 2: Q5 – Grouped Sales Query

| Forensic Field | Observed Value / Evidence |
|---|---|
| 1. Original question | `Show total sales for each region.` |
| 2. Reference SQL | `SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region` |
| 3. Expected result | `[(Coastal, 13000.0), (Deccan, 8500.0), (North, 12000.0)]` |
| 4. Detected intent | `primary_intent="sum"`, `intents=["sum", "group"]` |
| 5. Semantic linker candidates | `"total sales" -> regional_sales.sales (0.7325)`, `"sales" -> regional_sales.sales (1.0)`, **`"region" -> customers.region (0.78) vs regional_sales.region (0.78)` marked `ambiguous`** |
| 6. Query IR | `requires_clarification=True`, `clarification_type="ambiguous_aggregation"`, empty `aggregations`/`group_by` due to ambiguity errors |
| 7. Required tables | Erroneously widened to all 5 tables (`["customers", "order_items", "orders", "products", "regional_sales"]`) |
| 8. Selected columns | Unscoped 4-item mix: `customers.region`, `products.sales`, `regional_sales.region`, `regional_sales.sales` |
| 9. Filter conditions | None |
| 10. Aggregation spec | Empty (`errors`: `"Ambiguous SUM aggregation target (products.sales, regional_sales.sales)."`) |
| 11. Grouping / HAVING | Empty (`errors`: `"Ambiguous GROUP BY column for 'region'."`) |
| 12. Approved relationship paths | None connecting `customers` and `products`; only disconnected `regional_sales` contains BOTH `region` and `sales` (and weak many-to-many suggestion `customers.region = regional_sales.region`) |
| 13. Query-plan validation | `valid=False`, `requires_clarification=True`, `clarification_type="ambiguous_column"` |
| 14. Generated prompt | Not sent to Qwen (pipeline stopped before generation; note: `phase4_live_qwen_results.json` mistakenly copied Q4's stale `qwen_client.last_stats` token counts onto Q5/Q6) |
| 15. Actual Qwen output | `None` |
| 16. SQL AST summary | `None` |
| 17. Validation stage results | `{}` (stopped at planning) |
| 18. Execution / response | `http_status=200`, `success=False`, `error_category="clarification_required"`, `total_request_s=1.104s` |
| 19. Root causes | **Schema-linking & table-selection failure (`SemanticColumnLinker`, `QuestionAnalyzer`, `QueryPlanner`):** Is ambiguity genuine here? **No.** Only `regional_sales` (`sale_id`, `region`, `sales`) contains BOTH `region` and `sales` (no table joins `customers.region` to `products.sales`). Three compounding bugs broke resolution: **(a)** In `SemanticColumnLinker.link()`, aggregation keyword `"total"` in phrase `"total sales"` expanded and token-matched `customers.total_spent`, falsely counting `customers` as covering 2 concepts (`"total sales"` + `"region"`) equal to `regional_sales` (`best_cov=2` tie), disabling the covering-table bonus so `customers.region` tied `regional_sales.region` at `0.78`; **(b)** `QuestionAnalyzer.analyze()`'s literal substring scan added `products.sales` and `customers.region` unconditionally regardless of covering table; **(c)** `QueryPlanner._select_required_tables()` fell back to `list(all_schema_tables)` (`5` tables) instead of selecting the unique covering table `["regional_sales"]`, causing `QueryUnderstandingEngine` to treat `products.sales` vs `regional_sales.sales` and `customers.region` vs `regional_sales.region` as ambiguous. |

---

### Case 3: Q6 – `GROUP BY` and `HAVING` Query

| Forensic Field | Observed Value / Evidence |
|---|---|
| 1. Original question | `Show regions where total sales exceed 10000.` |
| 2. Reference SQL | `SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region HAVING SUM(sales) > 10000` |
| 3. Expected result | `[(Coastal, 13000.0), (North, 12000.0)]` |
| 4. Detected intent | `primary_intent="having"`, `intents=["sum", "having", "filter"]` |
| 5. Semantic linker candidates | **`"regions" -> customers.region (0.94) vs regional_sales.region (0.94)` marked `ambiguous`**, `"sales" -> regional_sales.sales (0.96)` |
| 6. Query IR | `requires_clarification=True`, `clarification_type="ambiguous_aggregation"`, empty `aggregations`/`group_by`/`having` due to 5-table `pref_set` ambiguity |
| 7. Required tables | Erroneously widened to all 5 tables (`["customers", "order_items", "orders", "products", "regional_sales"]`) |
| 8. Selected columns | Unscoped 4-item mix: `customers.region`, `products.sales`, `regional_sales.region`, `regional_sales.sales` |
| 9. Filter conditions | None (aggregate threshold must map to `HAVING`, not `WHERE`) |
| 10. Aggregation spec | Empty (`error`: `"Ambiguous SUM aggregation target (products.sales, regional_sales.sales)."`) |
| 11. Grouping / HAVING | Empty due to pre-resolution ambiguity across 5-table `pref_set` |
| 12. Approved relationship paths | None (only `regional_sales` holds both `region` and `sales`) |
| 13. Query-plan validation | `valid=False`, `requires_clarification=True`, `clarification_type="ambiguous_column"` |
| 14. Generated prompt | Not sent to Qwen (stopped at planning) |
| 15. Actual Qwen output | `None` |
| 16. SQL AST summary | `None` |
| 17. Validation stage results | `{}` |
| 18. Execution / response | `http_status=200`, `success=False`, `error_category="clarification_required"`, `total_request_s=1.287s` |
| 19. Root causes | **Same root cause as Q5:** Aggregation modifier `"total"` inside `"total sales exceed 10000"` matched `customers.total_spent`, creating a covering-table tie (`customers` vs `regional_sales`) and leaving `required_tables` at all `5` tables instead of the unique covering table `["regional_sales"]`. Once `pref_set` is scoped cleanly to `{"regional_sales"}`, both `SUM(regional_sales.sales) > 10000` (`HAVING`) and `GROUP BY regional_sales.region` resolve deterministically without ambiguity. |

---

### Case 4: Q7 – Top-N Products by Total Sales

| Forensic Field | Observed Value / Evidence |
|---|---|
| 1. Original question | `Show the top 3 products by total sales.` |
| 2. Reference SQL | `SELECT product_name, SUM(sales) AS total_sales FROM products GROUP BY product_name ORDER BY total_sales DESC LIMIT 3` |
| 3. Expected result | `[(Laptop, 130000.0), (Monitor, 18000.0), (Keyboard, 11000.0)]` |
| 4. Detected intent | `primary_intent="ranking"`, `intents=["sum", "ranking", "sort"]`, `limit_hint=3`, `sort_direction_hint="DESC"` |
| 5. Semantic linker candidates | `"total sales" -> products.sales (0.7725, selected)`, **`"sales" -> products.sales (1.0) vs regional_sales.sales (0.96)` marked `ambiguous`** (clamp at `1.0` compressed gap to `0.04 <= 0.06`!) |
| 6. Query IR | `required_tables=["products"]`, `aggregations=[SUM(products.sales)]`, **`group_by=[products.product_id]`** (instead of descriptive `product_name`), **`ordering=[products.sales DESC, aggregate_function=None]`** (instead of `SUM(products.sales) DESC`), `limiting={limit: 3, is_top_n: True}` |
| 7. Required tables | `["products"]`, `join.required_or_likely = False`, `intermediate_tables = []` |
| 8. Selected columns | Polluted with `products.sales`, **`regional_sales.sales`** |
| 9. Filter conditions | None |
| 10. Aggregation spec | `SUM(products.sales) AS sum_sales` |
| 11. Grouping / HAVING | `GROUP BY products.product_id` |
| 12. Approved relationship paths | `[]` (`status="not_required"` — `products` directly holds `product_id`, `product_name`, `price`, `sales` matching the evaluation definition `SUM(sales)` on `products`) |
| 13. Query-plan validation | `valid=True`, `clarification_type="ambiguous_column"` (non-blocking warning leaked into prompt) |
| 14. Generated prompt | `2,933` chars (`~838` est. tokens; live `prompt_eval_count=1052`). **`SCHEMA:` included 4 tables (`order_items`, `orders`, `products`, `regional_sales`) AND `orders.order_value = products.price` candidate AND `NOTE: 1 unrelated table(s) omitted: customers`!** `QUERY_PLAN:` showed `explicit_columns=products.sales, regional_sales.sales`, `group_by=products.product_id`, and `order_by=sales DESC`! |
| 15. Actual Qwen output | `SELECT products.product_id, products.product_name, SUM(order_items.quantity * products.price) AS total_sales FROM products JOIN order_items ON products.product_id = order_items.product_id JOIN orders ON order_items.order_id = orders.order_id JOIN regional_sales ON orders.order_id = regional_sales.sale_id GROUP BY products.product_id, products.product_name ORDER BY total_sales DESC LIMIT 3;` |
| 16. SQL AST summary | `Select` over 4-table `Join` computing `SUM(order_items.quantity * products.price)` |
| 17. Validation stage results | `syntax=True`, `schema=True`, `read_only=True`, `semantic=True`, `projection=True`, `aggregation=True`, **`relationship=False`**, **`consistency=False`** |
| 18. Execution / response | `http_status=200`, `success=False`, `error_category="sql_validation_failure"`, `retry_count=1`, `total_request_s=67.49s` |
| 19. Root causes | **(1) Prompt table leak (`PromptBuilder._collect_relevance_signals`):** lines 147–176 pulled `regional_sales` (from polluted `explicit_output_candidates`) AND `order_items`/`orders` (from `relationship_candidates`) into `plan_tables` despite `join_required=False`, exposing extraneous tables (`order_items`, `orders`, `regional_sales`) and inspiring Qwen to invent `quantity * price` across unapproved JOINs (`relationship=False` rightly blocked this!). **(2) Semantic linker clamping & table-mention weighting (`SemanticColumnLinker`):** capping confidence at `1.0` compressed the score gap between `products.sales` (in explicitly mentioned table `products`) and `regional_sales.sales` (unmentioned table) to `0.04 <= AMBIGUITY_MARGIN (0.06)`, creating a false ambiguity warning. **(3) Top-N `ORDER BY` & display column bug (`QueryUnderstandingEngine`):** trailing `.` in `"by total sales."` prevented the `m_ord` regex `$` anchor from matching, losing `aggregate_function="SUM"` in `order_by`; additionally, entity `GROUP BY` picked numeric `product_id` instead of descriptive display column `product_name`. |

---

## 3. Root-Cause Classification Matrix

| Query | Failure Type Breakdown | Legitimate Gate Action? |
|---|---|---|
| **Q2** | **False rejection** (`semantic` & `consistency` did not accept valid `IN` equivalent of `OR` on same column) + **PromptBuilder single-table scope leak** (exposed `orders` & `regional_sales` + dropped long `structured_filters`) | Yes on Attempt 2 (`relationship` rightly blocked invented JOINs); No on Attempt 1 (valid `IN` equivalence rejected) |
| **Q5** | **Schema-linking & table-selection failure** (`"total"` matched `customers.total_spent` canceling covering-table disambiguation for unique covering table `regional_sales`; `QueryPlanner` fell back to all `5` tables) | No (not genuine ambiguity once covering table & aggregate-keyword exclusion are applied) |
| **Q6** | **Schema-linking & table-selection failure** (same `"total"` modifier tie + 5-table fallback prevented deterministic `SUM` + `GROUP BY` + `HAVING` planning on `regional_sales`) | No (not genuine ambiguity once covering table & aggregate-keyword exclusion are applied) |
| **Q7** | **PromptBuilder single-table scope leak** (`order_items`, `orders`, `regional_sales` exposed in `SCHEMA:` despite `tables=products`) + **Score-clamp false ambiguity** (`products.sales` vs `regional_sales.sales`) + **QueryUnderstanding trailing punctuation / display-column bug** (`product_id` vs `product_name`, missing `SUM(...) DESC`) | Yes (`relationship` & `consistency` rightly blocked invalid `quantity * price` JOINs); upstream prompt/plan caused the model drift |

---

## 4. Metric Integrity Observation (`phase4_live_qwen_results.json`)

Inspection also revealed that in `phase4_live_qwen_eval.py`, lines 279–344 fell back to `getattr(main.qwen_client, "last_stats", {})` when `inference_metrics.ollama` was empty on clarification responses (`Q5` and `Q6`). That caused Q4's cached token counts (`874 / 20 / 23.329s`) to be recorded on Q5/Q6 JSON rows where Qwen was never invoked. Phase 4.1 must ensure skipped-LLM responses record `None` for Ollama token/inference metrics rather than reading stale `qwen_client.last_stats`.
