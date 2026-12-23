# Phase 3 Completion Report – Dynamic Schema Intelligence

## A. Executive Summary

Phase 3 replaced brittle exact-name relationship heuristics, single-edge join constraints, literal column matching, and hardcoded RAM-only confirmation phrases with an explainable, dataset-independent schema intelligence layer backed by persistent SQLite/SQLAlchemy relationship storage and SQLGlot AST join validation.

Key verified outcomes:
- **Backend Automated Suite:** `128/128` tests passed (`117.713s`, `0` failures, `0` errors), covering all `111` Phase 0–2.2 tests plus `17` new multi-part test groups (`test_phase3_schema_intelligence.py`) across schema profiling, relationship discovery, graph pathing, persistence/stale detection, semantic linking, multi-hop planning, relationship-aware SQL validation, and genuine Uvicorn restart persistence.
- **Frontend Verification:** `npm run lint` exited `0` and `npm run build` (`vite v8.3.0`) transformed `87` modules in `770ms` (exit `0`).
- **Live Qwen (`qwen2.5:1.5b`) Multi-Hop Verification:** Over a genuine Uvicorn HTTP server, `"Show customer names and the products they purchased."` planned a 3-hop path across `customers -> orders -> order_items -> products`, generated a valid 4-table JOIN SQL query (`0` retries), passed all `7` validation gates including `relationship: true` (`45.368s` total inference, `741` prompt tokens, `53` eval tokens), and returned all `4` expected customer-product rows. Separately, an inferred candidate scoring `0.97` paused cleanly with `requires_clarification: true` until explicitly confirmed.
- **Production Preservation:** `backend/databases/nl_to_sql.db` (`269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`, `hospital`: `7` rows, `hospital_data_1`: `7` rows) and `backend/uploaded_datasets/` (`40` files, `380,629` bytes) remain untouched.

---

## B. Existing Architecture Audit

Audited before edits in [PHASE_3_ARCHITECTURE_AUDIT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_3_ARCHITECTURE_AUDIT.md):
1. `SchemaExtractor` previously inferred relationships only when `left_normalized_name == right_normalized_name`, conflated case-folded value matches with exact SQLite equality joins, lacked schema-fingerprint caching, and omitted per-column role/null/cardinality telemetry.
2. `QueryPlanner` enforced `len(verified_relationships) != 1`, blocking multi-hop paths such as `customers -> orders -> order_items -> products`.
3. `QuestionAnalyzer` used literal token-sequence substring checks without pluralization, abbreviations, synonym groups, or type-aware candidate ranking.
4. `backend/main.py` stored `confirmed_relationships` and `pending_relationship_confirmations` only in memory and hardcoded `_is_explicit_relationship_confirmation` around `"name"` and `"same patient"` / `"same person"`.
5. `SQLValidationGate` verified table/column existence and read-only rules, but did not validate multi-table JOIN edges against approved relationships.

---

## C. New Schema Intelligence Architecture

```text
Workspace SQLite DB (active registered tables only)
  ▼
SchemaExtractor (backend/database/schema_extractor.py)
  ├── Bounded SQL stats + PK/FK + semantic_tokens + schema_fingerprint + profile cache
  ▼
RelationshipDiscoveryEngine (backend/intelligence/relationship_discovery.py)
  ├── Declared FKs (declared, verified=True)
  └── Multi-evidence Inference (heuristic confidence [0..1], exact vs case-folded overlap -> suggested)
  ▼
DatasetRegistry._relationships (backend/databases/registry.db)
  └── Persists declared/suggested/confirmed/rejected/stale per (workspace_id, schema_fingerprint)
  ▼
WorkspaceRelationshipGraph (backend/intelligence/relationship_graph.py)
  ├── Approved edges (declared + confirmed) vs separate suggested & rejected layers
  └── Cycle-safe BFS/Steiner shortest simple paths, max_hops, alternative-path ambiguity
  ▼
SemanticColumnLinker + QuestionAnalyzer -> Multi-Hop QueryPlanner -> PromptBuilder (4096 num_ctx budget)
  ▼
QwenClient / SQLGenerator -> SQLValidationGate (7 stages incl. AST JOIN Relationship Validation)
```

---

## D. Schema Profiling (`backend/database/schema_extractor.py`)

- **Table-level metadata:** `workspace_id`, `dataset_id`, `original_filename`, `table_name`, `row_count`, `column_count`, `primary_keys`, `foreign_keys`, and deterministic 16-char SHA-256 `schema_fingerprint`.
- **Column-level metadata:** `name`, `original_name`, `normalized_name`, `type`, `inferred_type` (affinity family), `nullable`, `primary_key`, `foreign_key`, `missing_count`, `null_proportion`, `distinct_count`, `uniqueness_ratio`, `cardinality_estimate`, `key_role` (`primary_key`, `foreign_key`, `identifier`, `metric`, `temporal`, `boolean`, `categorical`, `attribute`), `semantic_tokens`, and bounded `sample_values` (`LIMIT 20`).
- **Exclusions & Caching:** Filters all `sqlite_*` internal tables (`sqlite_sequence`, `sqlite_stat1`, etc.) and caches profiles keyed by `(resolved_db_path, sorted_tables, schema_fingerprint)`, automatically invalidating when DDL or row counts change.

---

## E. Relationship Discovery (`backend/intelligence/relationship_discovery.py`)

- **Evidence Sources:**
  1. Identifier name similarity (`compute_name_similarity` across CamelCase, snake_case, spaces, prefixes like `order_customer_id <-> customer_id`, `id` PKs, and domain-independent synonym clusters like `client_id <-> customer_id` or `cust_ref <-> customer_id`).
  2. SQLite type affinity compatibility (`INTEGER <-> INTEGER = 1.0`, `INTEGER <-> REAL = 0.7`, incompatible `INTEGER <-> TEXT = 0.0`).
  3. Bounded SQL value overlap (`LIMIT 5000`, computing **exact match overlap** separately from **case-folded overlap**).
  4. Referenced-side uniqueness (`>= 0.95`), cardinality (`one-to-one`, `many-to-one`, `many-to-many`), NULL proportion, and distinct sample size (`>= 2`).
- **Heuristic Confidence Formula (not a calibrated probability):**
  ```text
  raw_score = 0.20 * name_similarity
            + 0.10 * type_compatibility
            + 0.35 * exact_overlap
            + 0.20 * referenced_uniqueness
            + 0.10 * cardinality_consistency
            + 0.05 * null_health
  ```
- **Thresholds & Safeguards:**
  - `high >= 0.75`, `medium >= 0.50`, `low < 0.50`.
  - Coincidental names with `0` overlap or incompatible types are rejected immediately.
  - `many-to-many` candidates (`* 0.60`), high NULL proportion (`> 50%` -> `* 0.70`), `< 2` distinct samples (`* 0.75`), and case-folded-only matches (`case_mismatch_only=True`, `requires_transformation_review=True`, score capped `<= 0.45`) are penalized and flagged.
  - **All inferred candidates stay `status="suggested"`, `verified=False` regardless of score until explicitly confirmed.**

---

## F. Relationship Graph (`backend/intelligence/relationship_graph.py`)

- Strictly workspace-scoped (`nodes = workspace active tables`; ignores cross-workspace edges and out-of-scope nodes).
- Separates `approved_edges` (`declared` + `confirmed`) from `suggested_edges`, `rejected_edges`, and `stale_edges`.
- Deduplicates duplicate specs while preserving multiple distinct edges between the same two tables (e.g., `billing_addr_id` vs `shipping_addr_id`), handles cycles, self-referential edges, and composite foreign keys safely.
- `find_join_paths(required_tables, max_hops=4)` returns `approved`, `ambiguous` (multiple equal-length paths), `needs_confirmation` (suggested path exists), or `disconnected`.

---

## G. Confirmation and Persistence (`backend/storage/registry.py`, `backend/storage/schema_recovery.py`, `backend/main.py`)

- Added additive `relationships` table in `DatasetRegistry` (`registry.db`) persisting `relationship_id`, `workspace_id`, endpoints, `relationship_type`, `cardinality`, `status` (`declared`, `suggested`, `confirmed`, `rejected`, `stale`), `confidence_score`, `evidence_json`, table/schema fingerprints, and confirmation/rejection timestamps.
- `sync_discovered_relationships()` reconciles discoveries against persisted decisions and transitions `confirmed`/`rejected` decisions to `status="stale"` whenever participating tables disappear or underlying `schema_fingerprint` values change.
- Removed hardcoded `"NAME"` / `"same patient"` checks in `backend/main.py` and added structured endpoints:
  - `GET /workspaces/{workspace_id}/relationships`
  - `POST /workspaces/{workspace_id}/relationships/{relationship_id}/confirm` (idempotent; `403` cross-workspace; `404` missing; `409` stale)
  - `POST /workspaces/{workspace_id}/relationships/{relationship_id}/reject`
- Conversational confirmations still work dataset-independently by matching `relationship_id` or dynamic endpoint column tokens and persisting to `registry.db`.

---

## H. Semantic Column Linking (`backend/intelligence/semantic_linker.py`, `question_analyzer.py`)

- `SemanticColumnLinker` matches query phrases to columns using `exact_normalized`, `exact_tokens`, `word_order_variation` (`"total purchase" -> purchase_total`), `synonym_and_token_match` (`"cust_nm" <-> "customer name"`, `"txn_date" <-> "transaction date"`), `table_scoped_token_match`, `token_similarity`, and `sample_value_match`.
- Applies type-aware scoring (`integer`/`real`/`numeric` boosted for `average`/`sum`, `text` penalized) without embedding models or GPU dependencies.
- Preserves ties within `AMBIGUITY_MARGIN = 0.06` as `selected_status = "ambiguous"` with `alternative_candidates`.

---

## I. Multi-Hop Query Planning (`backend/intelligence/query_planner.py`, `backend/llm/prompt_builder.py`)

- `QueryPlanner` computes required tables and invokes `WorkspaceRelationshipGraph.find_join_paths(required_tables, max_hops=4)`.
- **Verified Multi-Hop Example:** Question `"Show customer names and product names"` yields `required_tables=["customers", "products"]`, `intermediate_tables=["orders", "order_items"]`, `join.status="approved"`, `approved_path` with 3 FK predicates, and `needs_clarification=False`.
- **Verified Ambiguous / Unconfirmed Examples:** Two equal-length paths or multiple edges between two tables yield `join.status="ambiguous"` with `alternative_paths`; an unconfirmed inferred path yields `requires_clarification=True`, `clarification_type="relationship_confirmation"`, `relationships=[...]`.
- `PromptBuilder` ensures `intermediate_tables` and `approved_path` predicates are retained in `relevant_tables` within the `4096`-token budget (`3456` prompt budget).

---

## J. SQL Validation (`backend/sql/sql_validator.py`, `backend/sql/sql_validation_gate.py`)

- Added SQLGlot AST-based `SQLValidator.validate_relationships(approved_relationships)` and wired it into `SQLValidationGate` as the `"relationship"` stage (7 total checks: `syntax`, `schema`, `relationship`, `semantic`, `read_only`, `projection`, `aggregation`).
- Resolves physical tables, table aliases, multi-hop `JOIN ... ON`/`USING`, and CTE column lineage (`_build_cte_column_lineage`), rejecting unconfirmed, rejected, wrong-column-pair, cross-workspace, and invalid CTE JOINs while preserving single-table queries.
- Repaired SQL from `SQLCorrector` is re-validated through the complete gate.

---

## K. Files Created and Modified

| File | Action | Purpose |
|---|---|---|
| `backups/source_phase3_prechange_20261218.zip` | Created | Pre-change backup (`178` files, `355,519` bytes, `testzip() -> None`) |
| `backend/intelligence/semantic_linker.py` | Created | Lightweight identifier tokenizer, type affinity, role classifier, semantic column linker |
| `backend/intelligence/relationship_discovery.py` | Created | Declared FK extractor, multi-evidence inference, exact vs case-folded overlap, heuristic scoring |
| `backend/intelligence/relationship_graph.py` | Created | Workspace-scoped graph, cycles/self-ref/multi-edge/composite support, multi-hop path & ambiguity finder |
| `backend/database/schema_extractor.py` | Modified | Table/column stats, fingerprints, SQLite internal exclusion, cache, discovery integration |
| `backend/storage/registry.py` | Modified | Additive `relationships` table, persistent confirm/reject, stale fingerprint invalidation |
| `backend/storage/schema_recovery.py` | Modified | Reconciles discovered relationships with registry, returns graph & persisted statuses |
| `backend/intelligence/question_analyzer.py` | Modified | Integrates `SemanticColumnLinker`, plural/token table hits, ambiguity tracking |
| `backend/intelligence/query_planner.py` | Modified | Graph-backed multi-hop planner, intermediate table & predicate emission, ambiguity handling |
| `backend/llm/prompt_builder.py` | Modified | Keeps intermediate tables & approved multi-hop JOIN predicates inside token budget |
| `backend/sql/sql_validator.py` | Modified | AST JOIN edge & CTE lineage validation (`validate_relationships`) |
| `backend/sql/sql_validation_gate.py` | Modified | Enforces `"relationship"` validation stage across initial and corrected SQL |
| `backend/main.py` | Modified | Removes hardcoded confirmation text, adds `/workspaces/{id}/relationships*` APIs, structured clarifications, gate wiring |
| `frontend/src/services/api.js` | Modified | Added `getRelationships`, `confirmRelationship`, `rejectRelationship` |
| `frontend/src/components/RelationshipPanel.jsx` | Created | Minimal UI card for candidate inspection, evidence, confirm/reject, and alternative join paths |
| `frontend/src/App.jsx` | Modified | Renders `RelationshipPanel` and handles confirm/reject refresh |
| `backend/tests/test_phase3_schema_intelligence.py` | Created | Automated unit, graph, validation, API persistence, and genuine Uvicorn restart suite |
| `docs/phase-reports/PHASE_3_ARCHITECTURE_AUDIT.md` | Created | Pre-implementation architecture audit |
| `docs/phase-reports/PHASE_3_COMPLETION_REPORT.md` | Created | Phase 3 completion report |
| `docs/project/SYSTEM_ARCHITECTURE.md` | Modified | Updated architecture diagram & pipeline with Phase 3 components |
| `docs/baseline/KNOWN_ISSUES.md` | Modified | Recorded resolved Phase 3 items & remaining backlog |

---

## L. Automated Test Results

### Backend Suite (`unittest`, using mocked `_MockFakeLLM` / `FakeLLM` for deterministic `/query` tests and isolated temp DBs)
Command:
```powershell
c:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project\backend\venv\Scripts\python.exe -B -m unittest discover -s c:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project\backend\tests -v
```
Result: **`Ran 128 tests in 117.713s — OK`** (`128/128` passed, `0` failures, `0` errors):
- All `111` Phase 0–2.2 tests passed without regression (including `test_phase1_regressions.py`, `test_phase1_1_prompt_and_inference.py`, `test_phase1_1_2_agg_and_proj.py`, `test_integrated_pipeline.py`, `test_phase2_dataset_management.py`, `test_phase2_2_genuine_restart.py`).
- All `17` Phase 3 test suites/scenarios in `test_phase3_schema_intelligence.py` passed (profiling, discovery, false positives, case-mismatch separation, graph cycles/multi-hop/ambiguity, confirm/reject/stale persistence across genuine Uvicorn restart, semantic linking, multi-hop planner, relationship-aware AST SQL validation + CTE check).

### Frontend Verification
- `npm run lint` (`eslint .`): **PASS** (exit `0`).
- `npm run build` (`vite v8.3.0`): **PASS** (`87 modules transformed` in `770ms`, exit `0`).

---

## M. Live Qwen Results (`qwen2.5:1.5b` via Ollama on Local Uvicorn Server)

1. **Unconfirmed Inferred Relationship Check (`workspace_id="w_inf"`, `clients.csv` + `invoices.csv`):**
   - Question: `"Show client_name and total from clients and invoices"`
   - Result: `HTTP 200`, `success: false`, `requires_clarification: true`, `clarification_type: "relationship_confirmation"`, `candidate_count: 1`, `top_confidence: 0.97` (correctly blocked without explicit confirmation).
2. **Live 4-Table Multi-Hop Declared-FK Query (`workspace_id="commerce_live"`):**
   - Question: `"Show customer names and the products they purchased."`
   - **HTTP Status / Success:** `200`, `success: true`
   - **Required Tables:** `["customers", "products"]`
   - **Intermediate Tables:** `["orders", "order_items"]`
   - **Approved Relationship IDs:** `["rel_67d7af8fc02d", "rel_bbb231ed1418", "rel_6d10d3d651c6"]`
   - **Approved JOIN Path:** `["orders.customer_id = customers.customer_id", "order_items.order_id = orders.order_id", "order_items.product_id = products.product_id"]`
   - **Prompt Metrics:** `chars=2669`, `estimated_tokens=763`, `budget_tokens=3456`, `schema_chars=786`
   - **Ollama Inference Metrics (`qwen2.5:1.5b`):** `prompt_eval_count=741`, `eval_count=53`, `load_duration_s=23.496`, `prompt_eval_duration_s=14.258`, `eval_duration_s=5.496`, `elapsed_s=45.368` (`0` retries)
   - **Generated SQL:**
     ```sql
     SELECT customers.customer_name, products.product_name 
     FROM customers 
     JOIN orders ON customers.customer_id = orders.customer_id 
     JOIN order_items ON orders.order_id = order_items.order_id 
     JOIN products ON order_items.product_id = products.product_id;
     ```
   - **Validations:** `syntax=true`, `schema=true`, `relationship=true`, `semantic=true`, `read_only=true`, `projection=true`, `aggregation=true` (`7/7` passed)
   - **Returned Records:** `[{"customer_name": "Ravi", "product_name": "Laptop"}, {"customer_name": "Ravi", "product_name": "Mouse"}, {"customer_name": "Priya", "product_name": "Keyboard"}, {"customer_name": "Ravi", "product_name": "Laptop"}]`

---

## N. Performance & Memory Considerations

- Value overlap queries cap rows via SQL `LIMIT 5000`, and NULL/uniqueness counts run inside SQLite (`COUNT(*)`, `COUNT(col)`, `COUNT(DISTINCT col)`) rather than loading full DataFrames into Python RAM.
- Schema profiles and discovery results are cached per `(db_path, sorted_tables, schema_fingerprint)`, preventing repeated full scans on unchanged schemas.
- Total prompt size for the 4-table multi-hop query was `2,669` chars (`741` actual Ollama tokens vs `4,096` `num_ctx`). No new Python or frontend runtime dependencies or GPU libraries were introduced.

---

## O. Remaining Issues (Out of Phase 3 Scope)

1. `VisualizationEngine` `"two_column"` mismatch with `ResultProcessor` (bar/pie/line chart generation) remains scheduled for visualization phase.
2. Full multilingual Telugu NLP / Telugu `AnswerGenerator` and database-backed persistent conversation history (`ConversationManager`) remain scheduled for Phase 4+.
3. Multi-workspace selector UI and `/upload-multiple` drag-and-drop UI remain scheduled for Phase 8 frontend redesign.
4. `SQLValidator` comma-joins without explicit `JOIN ... ON` predicates remain disallowed by design; implicit comma-join rewrites are not implemented.

---

## P. Phase 4 Readiness

**Verdict: READY FOR PHASE 4.**

All 19 mandatory Phase 3 acceptance criteria passed across automated tests (`128/128`), frontend lint/build, genuine OS process restart verification, and live 4-table `qwen2.5:1.5b` multi-hop execution, with zero modification to production `nl_to_sql.db` (`269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`) or `uploaded_datasets/` (`40` files, `380,629` bytes).
