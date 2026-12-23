# Phase 3 Architecture Audit — Schema Intelligence & Multi-Table Planning

**Date:** 2026-12-18  
**Backup Verified:** `backups/source_phase3_prechange_20261218.zip` (`178` files, `355,519` bytes, `testzip() -> None`)  
**Production Baseline Unchanged:** `nl_to_sql.db` SHA-256 `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`, `40` files (`380,629` bytes) in `backend/uploaded_datasets/`.

---

## 1. Existing Architecture & Flows (Verified Pre-Phase-3)

### A. Schema Extraction Flow (`backend/database/schema_extractor.py`, `backend/storage/schema_recovery.py`)
1. `recover_workspace_state(registry, workspace_id)` queries `registry.db` for active registered tables, verifies physical existence in the workspace SQLite DB, then invokes `extract_schema(db_path, allowed_tables=...)` and `SchemaAnalyzer(db_path).analyze(...)`.
2. `SchemaExtractor.extract()` reflects tables/columns/PKs/FKs via SQLAlchemy `inspect(engine)` and runs `_get_sample_values()` (`SELECT DISTINCT col LIMIT 20`).
3. **Limitation:** No table/column profiling metadata (`row_count`, `null_count`, `distinct_count`, `uniqueness_ratio`, `semantic_tokens`, `key_role`, schema fingerprint) is attached directly in `extract()` (some stats live separately in `SchemaAnalyzer`), and repeated calls re-scan up to 5,000 rows per column without fingerprint-based caching.

### B. Relationship Discovery Flow (`backend/database/schema_extractor.py:341-655`)
1. Compares every unordered pair of tables `(left_table, right_table)` only where `left_column["normalized_name"] == right_column["normalized_name"]`.
2. Checks coarse `_types_compatible` (numeric vs non-numeric only), fetches up to `5,000` non-null values into Python lists, and applies `.strip().casefold()` (`_normalize_value`).
3. Computes coverage and uniqueness over case-folded sets (`MIN_UNIQUENESS_RATIO = 0.98`, `MIN_OVERLAP_RATIO = 0.90`) and marks all passing candidates with static `"confidence": "high"`, `"verified": False`.
4. **Confirmed Limitations:**
   - Fails completely for semantically related but differently named identifiers (`client_id` ↔ `customer_id`, `order_customer_id` ↔ `customer_id`).
   - Conflates case-folded overlap (`ABC123` vs `abc123`) with exact SQLite equality JOIN semantics.
   - Provides no configurable multi-signal numeric confidence score `[0.0, 1.0]`, no explanation vector separating exact vs normalized overlap, and no NULL-proportion / sample-sufficiency safeguards.

### C. Query Planning & Question Analysis (`backend/intelligence/question_analyzer.py`, `query_planner.py`)
1. `QuestionAnalyzer.analyze(question)` inspects literal table names (`table.replace("_", " ")`) and exact contiguous column token sequences (with only `"no"/"num" -> "number"` aliases). Pluralization, abbreviations (`cust_nm`, `txn_date`), and type-aware candidate disambiguation are unsupported.
2. `QueryPlanner.build_plan(analysis)` collects declared FKs + inferred `_relationships`, sets `verified_relationships = [r for r in relevant_relationships if r.get("verified") is True]`, and enforces:
   ```python
   needs_clarification = join_required and len(verified_relationships) != 1
   ```
3. **Confirmed Limitations:**
   - Any multi-hop query (e.g., `customers -> orders -> order_items -> products` with `3` declared FKs) hits `len(verified_relationships) > 1` and fails with `"Multiple verified relationships are available"` instead of computing a valid JOIN path.
   - No workspace relationship graph, cycle handling, alternative-path ambiguity detection, or maximum hop bound exists.

### D. Relationship Confirmation & Validation (`backend/main.py`, `backend/sql/sql_validator.py`, `backend/sql/sql_validation_gate.py`)
1. `main.py` stores `pending_relationship_confirmations` and `confirmed_relationships` **in process RAM only** (lost on Uvicorn restart) and `_is_explicit_relationship_confirmation()` hardcodes regexes for literal `name` and phrases like `"same patient"` / `"same person"`.
2. `confirmed_relationships` is populated at line 2689 on confirmation but never queried in later turns or across sessions.
3. `SQLValidationGate` validates syntax, read-only, physical table/column schema, semantic filter hints, projection, and aggregation — **but has zero JOIN-predicate relationship validation**. A multi-table SQL query joining arbitrary or unconfirmed columns passes validation.
4. `frontend/src/App.jsx` lacks UI controls to inspect discovered relationships, confidence/evidence, confirm/reject suggestions, or choose among alternative join paths.

---

## 2. Proposed Phase 3 Architecture

```text
Dataset Upload / Workspace DB
  ▼
SchemaExtractor (bounded SQL stats + PK/FK + column semantic tokens + schema_fingerprint + cache)
  ▼
RelationshipDiscoveryEngine (backend/intelligence/relationship_discovery.py)
  ├── Declared FKs (highest trust, deterministic IDs)
  └── Multi-evidence Inference (name/token/synonym similarity, type affinity, exact vs case-folded overlap, cardinality, NULLs, composite & self-ref checks) -> Heuristic confidence [0..1] (all suggested initially)
  ▼
DatasetRegistry (backend/storage/registry.db — additive `relationships` table)
  ├── Persists declared/suggested/confirmed/rejected/stale decisions keyed by (workspace_id, relationship_id, schema_fingerprint)
  └── Stale invalidation when underlying table/column fingerprints change
  ▼
WorkspaceRelationshipGraph (backend/intelligence/relationship_graph.py)
  ├── Nodes: workspace tables; Edges: declared + confirmed (approved), plus separate suggested/rejected layers
  └── Path finder: shortest simple path, composite keys, cycles safe, max_hops bounded, alternative-path ambiguity detection
  ▼
SemanticColumnLinker + QuestionAnalyzer (token/abbreviation/alias/type-aware candidates + ambiguity preservation)
  ▼
Multi-Hop QueryPlanner -> Budgeted PromptBuilder -> SQLGenerator / QwenClient
  ▼
Relationship-Aware SQLValidator + SQLValidationGate (SQLGlot AST JOIN-edge verification against approved graph)
```

## 3. Files Requiring Creation / Modification

- **Created:**
  - `backend/intelligence/relationship_discovery.py`
  - `backend/intelligence/relationship_graph.py`
  - `backend/intelligence/semantic_linker.py`
  - `backend/tests/test_phase3_schema_intelligence.py`
  - `docs/phase-reports/PHASE_3_ARCHITECTURE_AUDIT.md` & `PHASE_3_COMPLETION_REPORT.md`
- **Modified:**
  - `backend/database/schema_extractor.py` (rich profiling metadata, semantic tokens, schema fingerprint & cache)
  - `backend/storage/registry.py` & `backend/storage/schema_recovery.py` (persistent `relationships` table, stale detection, graph recovery)
  - `backend/intelligence/question_analyzer.py`, `backend/intelligence/query_planner.py`, `backend/language/query_processor.py` (semantic column linking + multi-hop graph planning)
  - `backend/llm/prompt_builder.py`, `backend/sql/sql_validator.py`, `backend/sql/sql_validation_gate.py`, `backend/main.py` (relationship-aware prompts, JOIN AST validation, `/workspaces/{id}/relationships*` endpoints, structured clarification, removal of hardcoded confirmation phrases)
  - `frontend/src/services/api.js`, `frontend/src/App.jsx` (minimal relationship suggestion/confirm/reject panel & clarification display)
