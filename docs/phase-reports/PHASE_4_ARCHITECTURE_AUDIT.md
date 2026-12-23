# Phase 4 Architecture Audit – Existing Query Processing Pipeline

## 1. Purpose

This audit documents the actual verified query-processing architecture prior to Phase 4 code changes, reproduces historical concerns against the inspected source modules, and defines the minimal modular extensions required for Task B–P of Phase 4 without breaking Phase 0–3.1 guarantees.

---

## 2. Current Execution Flow (`POST /query` in `backend/main.py`)

```text
POST /query (question, workspace_id, dataset_id)
  ├── recover_workspace_state(dataset_registry, workspace_id)
  │     └── DB path, active tables, SchemaExtractor, WorkspaceRelationshipGraph
  ├── QueryProcessor(user_question, active_schema).process()
  │     └── Whitespace normalization + flat semantic_hints (categorical '=', numeric ops, yes/no)
  ├── ConversationManager.get_context_info(processed_query)
  ├── ContextResolver.resolve() -> resolved_query, merged_conditions
  ├── QuestionAnalyzer(active_schema).analyze(processed_query)
  │     ├── IntentClassifier.classify() -> flat intents list
  │     └── SemanticColumnLinker.link() -> selected_columns, ambiguous_links
  ├── QueryPlanner(active_schema, relationship_graph).build_plan(question_analysis)
  │     └── plan_version=2 dict (tables, join path, basic aggregation string, ordering hint)
  ├── PromptBuilder(..., query_plan=query_plan, num_ctx=4096).build_prompt()
  ├── SQLGenerator(qwen_client).generate() -> QwenClient (/api/generate qwen2.5:1.5b)
  ├── _normalize_generated_sql() + _get_requested_projection()
  ├── SQLCorrector(max_attempts=1) + SQLValidationGate
  │     ├── syntax (SQLValidator.validate)
  │     ├── read_only (SQLValidator.is_read_only)
  │     ├── schema (SQLValidator.validate_schema)
  │     ├── relationship (SQLValidator.validate_relationships)
  │     ├── semantic (SQLValidator.validate_semantic_constraints)
  │     ├── projection (_validate_requested_projection)
  │     └── aggregation (_validate_aggregation_intent)
  ├── Optional deterministic fallbacks in main.py (semantic table, projection fallback, deterministic repair, resolved conditions)
  ├── QueryExecutor.execute() (read-only SQLite)
  ├── ResultVerifier.verify() + AnswerGenerator.generate()
  └── ResultProcessor.process() + SQLExplainer.explain() + VisualizationEngine.generate()
```

---

## 3. Verified Defects & Gaps Against Phase 4 Requirements

### 3.1 `IntentClassifier` (`backend/intelligence/intent_classifier.py`)
- **Confirmed `top` → `maximum` Misclassification:** Line 20 defines `"maximum": [r"\bmaximum\b", r"\blargest\b", r"\bhighest\b", r"\btop\b"]`. Consequently, `"Show the top 5 highest-paid employees"` triggers `primary_intent = "maximum"` rather than a `ranking` / `limit` request, while `"highest salary of each department"` collides with grouped aggregation.
- **Missing Intent Classes:** No dedicated intent detection for `"ranking"` (top-N / bottom-N / rank), `"having"`, `"date_filter"` / temporal grouping, `"null_check"` (`IS NULL` / `IS NOT NULL`), `"range"` (`BETWEEN`), `"in_list"` (`IN` / `NOT IN`), `"pattern_match"` (`LIKE`), `"nested_logic"` (`AND`/`OR`/parentheses), or `"subquery"` (`EXISTS`, aggregate comparison, CTEs).
- **No Conflicting-Signal / Ambiguity Handling:** Returns a single flat list without distinguishing ranking vs scalar `MAX`/`MIN` conflicts or clarifying unclear intents.

### 3.2 `QueryProcessor` (`backend/language/query_processor.py`)
- **Limited Filter Extraction:** Only extracts:
  - exact categorical value matches (`=`),
  - binary numeric comparisons (`>`, `<`, `>=`, `<=`, `!=`, `=`),
  - `yes`/`no` boolean flags.
- **Missing Condition Types:** No extraction or representation for `BETWEEN`, `IN` / `NOT IN`, `LIKE` / `NOT LIKE` pattern matching, `IS NULL` / `IS NOT NULL`, or nested `AND` / `OR` boolean groups with preserved grouping/precedence (e.g., `A AND (B OR C)` vs `(A AND B) OR C`).
- **Missing Date/Temporal Interpretation:** `_is_numeric_column()` explicitly filters out `"date"`/`"time"` types, so date equality, ranges, `before`/`after`, month/year filters, invalid dates, and ambiguous multiple date columns are completely unparsed.
- **Numeric Value Grounding Caveat:** Numeric hint extraction in `_extract_numeric_condition()` relies on regex around exact column names; semantic synonyms (`"pay"`, `"spent"`, `"priced"`) need schema-grounded semantic column linking before numeric/range binding.

### 3.3 `QuestionAnalyzer` (`backend/intelligence/question_analyzer.py`) & `SemanticColumnLinker` (`semantic_linker.py`)
- `QuestionAnalyzer.analyze()` calls `SemanticColumnLinker` for column linking, but returns flat `mentioned_columns` without distinguishing column roles (`projection` vs `filter` vs `aggregation` vs `grouping` vs `ordering` vs `having` vs `date_filter`) or resolving multi-aggregation / grouped ranking intent.
- `QueryPlanner` receives `analysis` with no condition AST, no multi-aggregate specs, no `GROUP BY` column list, no `HAVING` expressions, no `LIMIT` / `OFFSET` count, no `ORDER BY` targets, and no explicit-vs-inferred field confidence map.

### 3.4 Lack of Structured IR (`query_ir.py`) & Pre-Generation Plan Validation
- `QueryPlanner` constructs `plan_version = 2` directly as a loosely typed dict where:
  - `filters` is merely `{"needs_filter_interpretation": bool}`,
  - `aggregation` only holds `{"type": str | None}` (no target column, alias, distinct flag, or multiple aggregates),
  - `ordering` only holds `{"requested": bool, "direction_hint": str | None}` (no column targets, no limit),
  - there is no `having`, `grouping`, `date_filters`, `subquery_pattern`, or structured logical condition tree.
- There is **no pre-LLM query-plan validator** (`QueryPlanValidator`). Invalid plans (missing tables/columns, unapproved joins, incompatible aggregate types, invalid filter data types, incoherent `GROUP BY`/`HAVING`, invalid `ORDER BY`/`LIMIT`, cross-workspace tables) can only fail downstream or rely on the 1.5B LLM.

### 3.5 `SQLValidator` & `SQLValidationGate` (`backend/sql/sql_validator.py`, `sql_validation_gate.py`)
- **Subquery / Derived Table / CTE Schema Scoping Gap (`validate_schema`):** `_get_table_aliases()` skips CTE names, and `validate_schema()` checks every `exp.Column` globally against physical `available_tables`. Columns selected from CTEs or derived tables (`FROM (SELECT ...) AS sub`) or aliased CTE outputs can trigger false `Unknown column` errors unless scoped properly with CTE/derived-table lineage!
- **Limited Semantic Validation:** `validate_semantic_constraints()` only checks flat binary `semantic_hints` (`=`, `!=`, `>`, `<`, `>=`, `<=`). It cannot validate `BETWEEN`, `IN`/`NOT IN`, `LIKE`, `IS NULL`/`IS NOT NULL`, nested `AND`/`OR` precedence, `GROUP BY`, `HAVING`, `ORDER BY` direction, `LIMIT`, or SQL-to-plan consistency.
- **No AST Consistency Check vs Structured Plan:** Syntax, read-only, schema, and JOIN edges are validated, while projection omissions, extra invented filters, boolean grouping inversions (`A AND (B OR C)` vs `(A AND B) OR C`), wrong aggregate functions/targets, missing `GROUP BY`/`HAVING`, wrong `ORDER BY` direction, or wrong `LIMIT` on Top-N can pass unless caught by minimal regex checks in `main.py`.
- **Single-Aggregate Limitation in `main.py`:** `_detect_aggregation_intent()` uses simple regex and treats `"top"`/`"highest"` conflated with `MAX` unless handled carefully; `_validate_aggregation_intent()` checks only a single `exp.Select` aggregate without `GROUP BY`/`HAVING` coherence.

### 3.6 `PromptBuilder` (`backend/llm/prompt_builder.py`) & `SQLGenerator` (`sql_generator.py`)
- `PromptBuilder._build_query_plan_section()` serializes only `operation`, `tables`, `required_tables`, `intermediate_tables`, `join`, and `warnings` — omitting structured filters, aggregations, `GROUP BY`, `HAVING`, `ORDER BY`, `LIMIT`, and subquery hints from the prompt's `QUERY_PLAN` section.
- Existing `4096` `num_ctx`, token budget stages, and `PromptBudgetExceededError` work cleanly and must be preserved.

### 3.7 `ResultProcessor` (`backend/result/result_processor.py`)
- `_is_single_value(columns, rows)` checks only `len(rows) == 1 and len(columns) == 1`, misclassifying ordinary 1-row single-column lookups (e.g., `"Show customer name for ID 1"` or `LIMIT 1`) as scalar aggregate `"single_value"`.
- `_is_grouped_result()` treats any non-1x1 query with regex `(count|avg|...)` identically to `GROUP BY`, without metadata distinguishing multi-aggregate rows, grouped aggregations, NULL-only values, or truncated results.

### 3.8 Frontend Clarification Handling (`frontend/src/App.jsx`)
- `App.jsx` checks `if (data && data.success === false)` and sets `error`, which displays alongside `queryResult` if `queryResult` is rendered, and does not explicitly banner `requires_clarification` / `clarification_type` / plan validation warnings separately from SQL execution errors.

---

## 4. Proposed Phase 4 Architecture Extensions

1. **Structured Query IR (`backend/intelligence/query_ir.py`):**
   - Formal dataclass/dict-convertible IR (`QueryIR`, `LogicalGroup`, `ConditionLeaf`, `AggregationSpec`, `OrderingSpec`, `DateFilterSpec`, `SubquerySpec`, `ProjectionItem`, `FieldConfidence`) representing both explicit user requirements and inferred candidates with evidence and clarification reasons.
2. **Enhanced Intent Classifier (`backend/intelligence/intent_classifier.py`):**
   - Separates `ranking` (top-N / bottom-N) from scalar `maximum`/`minimum` and `grouped_max`/`grouped_min`, detects `having`, `date_filter`, `null_check`, `range`, `in_list`, `pattern_match`, `nested_logic`, `subquery`, and detects conflicting/ambiguous intent signals.
3. **Structured Condition, Date, Aggregation, Ranking & Subquery Extraction (`backend/intelligence/query_understanding.py` / `question_analyzer.py` / `query_processor.py`):**
   - Parses comparison operators, `BETWEEN`, `IN` / `NOT IN`, `LIKE`, `IS NULL` / `IS NOT NULL`, nested `AND`/`OR` precedence (preserving `A AND (B OR C)`), safe date formats + ambiguous date-column detection + bounded date ranges, typed aggregations + `GROUP BY` + `HAVING`, Top-N vs ordering without LIMIT, tie-ambiguity checks, and supported subquery/CTE patterns (`IN (subquery)`, `EXISTS` / `NOT EXISTS`, scalar aggregate comparison, simple CTEs).
   - Multi-table aggregation safety: checks 1-to-many join cardinality (`relationship_graph` / cardinality metadata) and warns/adjusts or requests clarification if parent-side metric multiplication risk occurs.
4. **Query Plan Builder & Validator (`backend/intelligence/query_planner.py`, `backend/intelligence/query_plan_validator.py`):**
   - Emits `plan_version = 3` (backward-compatible with all `plan_version = 2` keys + `query_ir` structured plan) and validates every plan before Qwen invocation (`validate_query_plan()`): tables/columns existence, workspace scoping, approved joins, aggregate type compatibility, filter type compatibility, `GROUP BY`/`HAVING` coherence, `ORDER BY` validity, bounded `LIMIT`, nested condition integrity, and conflict detection.
5. **PromptBuilder + Scoped Subquery/CTE Validation + Semantic SQL-Plan Consistency (`backend/llm/prompt_builder.py`, `backend/sql/sql_validator.py`, `backend/sql/sql_consistency.py`, `backend/sql/sql_validation_gate.py`):**
   - Extends `PromptBuilder._build_query_plan_section()` concisely within `4096` `num_ctx` budget.
   - Enhances `SQLValidator` (`validate_schema`, `validate_relationships`) to resolve CTE & derived-table column lineage and nested subquery joins.
   - Adds AST-based `SQLPlanConsistencyValidator` (`consistency` stage in `SQLValidationGate`) checking projection, filters, boolean grouping precedence, aggregates, `GROUP BY`, `HAVING`, `ORDER BY`, `LIMIT`, JOIN edges, and workspace tables without brittle string matching.
6. **Result Semantics (`backend/result/result_processor.py`), Evaluation Runner (`backend/evaluation/`), Minimal Frontend Clarification Banner (`frontend/src/App.jsx`):**
   - Fixes `ResultProcessor` classification (`table`, `scalar_aggregate`/`single_value`, `multi_aggregate`, `grouped`, `ranking`, `empty`, `null_only`, `truncated`, `error`) using SQL AST/query plan cues.
   - Adds reproducible evaluation metrics runner (`backend/evaluation/evaluator.py`) for Task P.
   - Adds clean clarification callout in `frontend/src/App.jsx` when `needs_clarification` / `requires_clarification` is true.
