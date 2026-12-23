# Known Issues (Updated After Phase 7)

Confirmed technical issues, bugs, and gaps tracked from Phase 0 through Phase 7.

## Resolved in Phase 1

1. **[FIXED in Phase 1] Single-Table Semantic Validation Rejected Valid Unqualified SQL (`backend/sql/sql_validator.py`)**
2. **[FIXED in Phase 1] Missing `axios` Dependency in `frontend/package.json`**
3. **[FIXED in Phase 1] Undisposed SQLAlchemy Engines Causing Windows File Locks**
4. **[FIXED in Phase 1] Missing `backend/requirements.txt` & Missing `xlrd`**
5. **[FIXED in Phase 1] Out-of-Sync Integration Tests (`backend/tests/test_integrated_pipeline.py`)**
6. **[FIXED in Phase 1] Unlabelled Numeric Hint Misattribution (`backend/language/query_processor.py`)**
7. **[FIXED in Phase 1] Qwen Response Parsing Marker & Multi-Statement Truncation (`backend/llm/qwen_client.py`)**

## Resolved in Phase 1.1 & Phase 1.1.2

8. **[FIXED in Phase 1.1] Prompt Bloat & Context-Unaware PromptBuilder (`backend/llm/prompt_builder.py`, `backend/main.py`)**
9. **[FIXED in Phase 1.1] Undifferentiated Ollama / Model HTTP 500 Handling**
10. **[FIXED in Phase 1.1] `_get_requested_projection` Rejected `SELECT *` on `"Show all ..."` Queries**
11. **[FIXED in Phase 1.1.2] Aggregation Column Resolution Picked Longest Text Column**
12. **[FIXED in Phase 1.1.2] Projection Detection Picked Ordering Columns**

## Resolved in Phase 2

13. **[FIXED in Phase 2] Global Mutable State & Lost DB State on Restart (`backend/main.py`, `backend/storage/registry.py`, `backend/storage/schema_recovery.py`)**
    - Replaced in-memory-only schema/DB authority with a persistent SQLAlchemy metadata registry (`backend/databases/registry.db`) and per-workspace isolated SQLite databases. FastAPI restarts recover workspaces, active datasets, tables, and schemas automatically without re-uploading.
14. **[FIXED in Phase 2] Dataset Validation, Cleaning, Normalization & Multi-Dataset Overwrite Risks (`backend/dataset/*`)**
    - Added content-based validation (magic bytes/archive inspection, size/row/column/sheet limits, CSV syntax/encoding/delimiter checks), deterministic column normalization for duplicate/empty/reserved-keyword headers, transparent NULL missing-value preservation, per-workspace multi-table coexistence without overwrite, soft-delete/restore lifecycle APIs, and rollback cleanup on upload failures.
    - `SchemaExtractor.extract()` and `SchemaAnalyzer.analyze()` now filter `sqlite_*` internal tables and support explicit `allowed_tables` scoping.

## Resolved in Phase 3

15. **[FIXED in Phase 3] Hardcoded Relationship Confirmation & Unread `confirmed_relationships` (`backend/main.py`, `backend/storage/registry.py`)**
    - Removed hardcoded `"NAME"` / `"same patient"` checks; added structured `/workspaces/{id}/relationships`, `/confirm`, and `/reject` APIs backed by persistent `registry.db` storage with fingerprint-based stale invalidation.
16. **[FIXED in Phase 3] Single-Edge Join Limit, Identical-Name-Only Inference, Case-Folded Conflation & Literal Column Matching**
    - Replaced with `RelationshipDiscoveryEngine` (exact vs case-folded overlap, heuristic confidence scoring), `WorkspaceRelationshipGraph` (multi-hop BFS/Steiner, ambiguity detection), `SemanticColumnLinker`, and SQLGlot AST JOIN relationship validation in `SQLValidationGate`.

---

## Remaining Open Issues (For Phases 4+)

### High-Severity Issues

1. **Broken Chart Visualization Contract (`backend/visualization/visualization_engine.py:48-52`)**
   - `VisualizationEngine.generate()` checks `if result_type == "two_column":`, whereas `ResultProcessor` only returns `"error"`, `"empty"`, `"single_value"`, `"ranking"`, `"grouped"`, `"table"`. Bar and pie charts are dead code; `line` charts are unimplemented in the backend.

### Medium-Severity Issues

3. **Frontend Workspace & Multi-Upload UI Controls Remaining (`frontend/src/App.jsx`, `frontend/src/components/DatasetUpload.jsx`)**
   - Backend workspace/dataset APIs are wired in `frontend/src/services/api.js`, `App.jsx` supports multi-table schema summaries, renders a dedicated "Clarification Needed" notice card on ambiguity/clarification responses, and gates `queryResult.success` rendering, and `DatasetUpload.jsx` passes `workspaceId`. Full UI controls for creating/switching workspaces, multi-file upload, `queryResult.answer`, and conversation history remain planned for UI phases.
4. **English-Only `AnswerGenerator`, `SQLExplainer` & Hardcoded 3-City Aliases (`[RESOLVED in Phase 7]`):**
   - `LanguageDetector`, `MultilingualNormalizer`, `localization.py`, bilingual `SemanticColumnLinker`, `AnswerGenerator`, `SQLExplainer`, `PromptBuilder`, `IRUpdater`, and `DatasetRegistry` (`preferred_language` / `source_language`) now support `en`, `te`, `mixed`, and bounded `transliterated_te` converging to the single shared `QueryIR` (`310/310` backend tests passing).
5. **Remaining Open Multilingual / Live Model Items (Observed in Phase 7 Live Evaluation):**
   - Live `qwen2.5:1.5b` failed to emit `GROUP BY ... HAVING SUM(...)` on single-table `dataset` for Example F across all 4 languages (correctly rejected by `SQLValidationGate`).
   - Conversational `IRUpdater` retains prior `COUNT(*)` when a follow-up says `"Show <val> instead."`, and `"<old> బదులుగా <new>"` explicit two-value Telugu replacement requires a dedicated value-swap rule.
   - `english_telugu_nl2sql.jsonl` contains `400` deterministic pairs marked `"validation_status": "unvalidated"` pending native Telugu speaker review.

### Low-Severity / Hygiene Issues

6. **No Multi-User Authentication / Authorization (JWT).**
7. **Workspace Clutter & Archived Suites:** Archived phase directories, `backend.zip`, unused `frontend/src/App.css`, and empty legacy folders remain preserved intentionally until cleanup phase.
8. **[RESOLVED in Phase 4.1.1] Q2 Nested Precedence & Q6 Case A HAVING Validation (`backend/sql/sql_consistency.py`, `backend/intelligence/query_understanding.py`, `backend/main.py`):** While local `qwen2.5:1.5b` still occasionally omits parentheses on initial nested-Boolean generation (`Q2`) or retries `WHERE SUM(...)` before `HAVING` (`Q6`), canonical Boolean AST comparison + guarded Query-IR deterministic Boolean repair + Case A/B/C HAVING semantics raised live evaluation to `11/11 (100.00%)` valid SQL and execution accuracy (`9/11` exact normalized SQL match across consistent `n = 11` denominator).
9. **[RESOLVED in Phase 5] SQL Execution Timeout, URI Read-Only Isolation, Complexity Guards, Workspace Path Validation & Concurrency Controls:** Resolved via `ExecutionSecurityConfig`, `QueryExecutor` (`mode=ro`, `PRAGMA query_only=ON`, allow/deny authorizer, `set_progress_handler`, `:p_k` parameterization, bounded `fetchmany`, concurrency semaphore), `SQLValidator` deep AST/complexity checks, `validate_workspace_id` / `validate_workspace_database_path`, and path-redacted structured API errors (`275/275` tests passing).
10. **[RESOLVED in Phase 6] In-Memory Conversation State, Regex WHERE Splitting & Ephemeral Clarifications (`backend/storage/registry.py`, `backend/conversation/*`, `backend/main.py`):** Replaced workspace RAM-only conversation history with additive SQLAlchemy tables (`conversations`, `conversation_messages`, `conversation_states`) enforcing workspace isolation, optimistic revision locking, persisted clarifications, schema/relationship stale invalidation, multi-signal follow-up detection, and authoritative QueryIR + SQLGlot AST clause updates (`7/7` live multi-turn Qwen + genuine Uvicorn restart verified). Also resolved `sample_value_match` projection pollution in `QueryUnderstandingEngine.build_ir()`.
