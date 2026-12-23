# Phase 6 Architecture Audit – Conversational Query Processing

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Phase:** Phase 6 – Conversational Query Processing  
**Date:** 2026-12-21  
**Baseline Verified Prior to Code Changes:**
- Backend test suite: **`275/275` passed** (`131.578s`)
- Frontend ESLint + Vite production build: **passed** (`exit 0`, `87` modules, `584ms`)
- Pre-change backup created & verified: `backups/source_phase6_prechange_20261221.zip` (`547,731` bytes, `206` files, `testzip() = None`); all `13` prior archives intact
- Production DB (`backend/databases/nl_to_sql.db`): `49,152` bytes, SHA-256 `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`, tables `hospital` (`7`), `hospital_data_1` (`7`)
- Production `registry.db` exists: `False`
- `backend/uploaded_datasets/`: `40` files, `380,629` bytes, manifest SHA-256 `6d2b847aec85221621a8e0bbdbe5a9df48e9168be502d0ad9bcd8aa5576a7c9d`

---

## 1. Existing Conversation Architecture

The current codebase implements conversational handling across two legacy Phase 0–1 modules and process-local globals in [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py):

1. [conversation_manager.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/conversation_manager.py) (`ConversationManager`):
   - Stores an unbounded list `self.history = []` purely in RAM (instantiated in `main.py` via global `conversation_managers: dict[str, ConversationManager]`, one shared list per workspace).
   - `add_query()` stores only `{turn, original_query, processed_query, generated_sql, result_summary}`.
   - `is_follow_up_question()` relies exclusively on regex keyword lists (`reference_patterns`, `follow_up_patterns`, `independent_patterns`).
   - `get_relevant_context()` returns at most the single latest dict containing `generated_sql` (`[item]`).
2. [context_resolver.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/context_resolver.py) (`ContextResolver`):
   - Extracts previous filters via regex (`_extract_where_conditions()`) slicing SQL between `WHERE` and `GROUP BY|ORDER BY|LIMIT|HAVING|;|$` and splitting exclusively on `re.split(r"\s+\bAND\b\s+", ...)`.
   - Extracts current conditions from `semantic_hints` or a regex numeric comparison parser (`_infer_numeric_replacement()`).
   - `_merge_conditions()` replaces any previous condition matching the same column name and otherwise appends, returning flat string fragments in `merged_conditions`.
   - Passes `resolved_query` (text concatenation of constraints) to PromptBuilder and flat `merged_conditions` to `main.py` stages `9` and `10` (`_enforce_resolved_conditions()`), which explicitly aborts whenever SQL contains `JOIN`, `GROUP BY`, `HAVING`, `DISTINCT`, `WITH`, subqueries, `OR`, `BETWEEN`, `IN`, or `LIKE`.
3. **Clarification State in `main.py`:**
   - Stored in global process-memory dict `pending_relationship_confirmations: dict[str, dict]`, keyed by `"{workspace_id}:{db_path}"` rather than by conversation.
   - Cleared wholesale on `/upload` and `/upload-multiple` and lost on every FastAPI restart.
4. **Frontend (`App.jsx`, `api.js`):**
   - [App.jsx](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/frontend/src/App.jsx) sends stateless `POST /query` calls with only `{ query, workspace_id }` and renders only the single latest `queryResult`. There is no conversation creation, conversation switcher, message timeline, query reset, or multi-turn clarification flow.

---

## 2. Current Query-State Flow

```
POST /query (stateless payload: query, workspace_id, dataset_id)
  └─▶ check global pending_relationship_confirmations[ws:db] (RAM only)
  └─▶ QueryProcessor -> processed_query, semantic_hints
  └─▶ ws_conversation_manager.get_context_info() (single RAM history per workspace)
  └─▶ ContextResolver(previous_sql, semantic_hints) -> regex WHERE split -> string merged_conditions
  └─▶ QuestionAnalyzer(processed_query) -> QueryPlanner.build_plan() -> fresh QueryIR (ignores prior QueryIR!)
  └─▶ PromptBuilder(last 2 SQL turns + fresh QueryIR + merged_conditions text) -> Qwen
  └─▶ SQLValidationGate + SQLCorrector + _enforce_resolved_conditions() (overwrites single-table WHERE only)
  └─▶ QueryExecutor -> ResultVerifier -> ws_conversation_manager.add_query()
```

Critically, Phase 4 introduced `QueryIR` ([query_ir.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_ir.py)) and `SQLPlanConsistencyValidator` ([sql_consistency.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/sql_consistency.py)), which are rebuilt from scratch from the single-turn `processed_query` on every request without reading prior conversation `QueryIR` state.

---

## 3. Verification of Historical Limitations

Every historical issue listed in the audit brief is **confirmed present** in the current codebase:

| Historical Finding | Audit Verdict & Evidence |
|---|---|
| 1. Conversation history held only in memory | **Confirmed** (`ConversationManager.history = []` in RAM, keyed only by `workspace_id` in `main.py`). |
| 2. Regex-only follow-up detection | **Confirmed** (`ConversationManager.is_follow_up_question` and `ContextResolver._is_reference_to_previous_context` inspect only fixed regex lists; lacks entity continuity, new-topic shift detection, projection/sort/agg follow-ups like `"Sort by spending"` without pronouns, or `"Top 5"`). |
| 3. `ContextResolver` regex WHERE splitting | **Confirmed** (`_extract_where_conditions` splits solely on `\s+\bAND\b\s+`). |
| 4. Corruption of `OR`, parens, `BETWEEN` | **Confirmed** (`WHERE a = 1 OR b = 2 AND c = 3` or `BETWEEN 10 AND 20` splits inside `BETWEEN ... AND ...` or mis-groups `OR`; `_enforce_resolved_conditions` only parses basic `EQ/NEQ/GT/GTE/LT/LTE` comparisons and rejects all nested/compound logic). |
| 5. Same-column updates overwrite unrelated predicates | **Confirmed** (`ContextResolver._merge_conditions` compares `previous_column.casefold() == current_column.casefold()`, silently overwriting prior bounds such as `age > 20` if a second `age` bound like `age < 60` is added). |
| 6. No reliable conversation persistence | **Confirmed** (no SQLite tables in `DatasetRegistry` or elsewhere store conversations, messages, or `QueryIR`). |
| 7. No conversation recovery across restarts | **Confirmed** (`_lifespan` recovers workspace/schema/relationships from `registry.db`, not conversations or dialogue state). |
| 8. No separation between independent conversations | **Confirmed** (only one `ConversationManager` exists per workspace; separate browser tabs/analyses pollute the same history, and `/upload` wipes the entire workspace's conversation history). |
| 9. Loss of pending clarifications / confirmations | **Confirmed** (`pending_relationship_confirmations` is process-local RAM; unrelated `"yes"` handling can drift, and schema invalidation does not expire conversation-scoped pending actions). |

---

## 4. Proposed Phase 6 Architecture

To make `QueryIR` the authoritative conversational query state without breaking existing Phase 0–5 tests (`test_integrated_pipeline.py`, `QueryPlanner`, `SQLPlanConsistencyValidator`, `QueryExecutor`):

### A. Single-Source Persistent Storage in `DatasetRegistry` ([registry.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/registry.py))
- Extend `DatasetRegistry._metadata` additively (safe `create_all`, preserving all existing `workspaces`, `datasets`, `relationships` rows) with three workspace-scoped tables:
  1. `conversations`: `conversation_id`, `workspace_id` (FK `workspaces`), `title`, `created_at`, `updated_at`, `last_activity_at`, `status` (`active`, `needs_refresh`, `archived`), `current_revision` (integer optimistic lock), `schema_fingerprint`, `relationship_graph_fingerprint`.
  2. `conversation_messages`: `message_id`, `conversation_id` (FK `conversations`), `workspace_id`, `sequence_number` (unique `(conversation_id, sequence_number)`), `role`, `original_message`, `normalized_message`, `timestamp`, `query_revision`, `processing_status`, `clarification_status`, `generated_sql`, `result_metadata_json`, `error_info_json`.
  3. `conversation_states`: `conversation_id` (PK & FK `conversations`), `workspace_id`, `query_revision`, `query_ir_json`, `query_plan_json`, `last_successful_sql`, `last_successful_question`, `selected_tables_json`, `approved_relationship_ids_json`, `filters_json`, `projections_json`, `aggregation_json`, `grouping_json`, `ordering_json`, `limiting_json`, `pending_clarification_json`, `last_result_metadata_json`, `active_dataset_ids_json`, `schema_fingerprint`, `relationship_graph_fingerprint`, `updated_at`.
- All conversation writes run inside SQLAlchemy `with engine.begin()` transactions with optimistic `current_revision` check (`WHERE conversation_id = ... AND current_revision = expected_rev`), preventing concurrent double-writes / silent overwrites, and only committing successful turns after verified execution (while persisting failed-turn/clarification error messages without mutating `last_successful_sql` / valid `query_ir_json` except when storing a structured `pending_clarification`).

### B. Structured Dialogue State Manager (`backend/conversation/dialogue_state.py`)
- Defines typed dataclasses (`DialogueState`, `PendingClarification`, `ResultMetadata`, `QueryIRPatchOp`) managing:
  - Conversation & revision identity + recent bounded turns
  - Authoritative `QueryIR` + structured projection/filter/aggregation/grouping/HAVING/ORDER/LIMIT/join state
  - Schema & relationship validation against live `recover_workspace_state()` output (invalidating state when schema fingerprint changes, a referenced dataset/column disappears, or a referenced relationship becomes `stale` or `rejected`)
  - Reference-resolution context distinguishing full table vs filtered population vs projected columns vs grouped vs scalar aggregate vs truncated preview.

### C. Multi-Signal Follow-Up Detector & AST/IR State Updater ([context_resolver.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/context_resolver.py) & `backend/conversation/ir_updater.py`)
- Multi-signal follow-up scorer combining: prior execution presence, active pending clarification match, anaphoric pronouns (`them`, `those`, `these`, `it`, `their names`), entity/table continuity, delta operators (`only those`, `instead`, `also include`, `remove`, `exclude`, `sort by`, `top N`, `group by`, `change`), explicit reset cues (`start over`, `show all ...`), independent new-table/topic shift detection (e.g., `"Calculate average salary by department"` after `"Show customers from Vizag"`), and ambiguity detection when uncertain.
- Applies typed update operations directly onto a cloned `QueryIR`:
  - `add_filter`, `replace_filter`, `remove_filter`, `clear_all_filters`, `add_projection`, `replace_projection`, `remove_projection`, `set_ordering`, `replace_ordering`, `set_limit`, `remove_limit`, `set_aggregation`, `replace_aggregation`, `set_grouping`, `set_having`, `clear_grouping`, `add_required_table`, `reset_query`
  - Preserves nested `AND`/`OR`/`NOT`, `BETWEEN`, `IN`, `NOT IN`, `IS NULL`/`IS NOT NULL`, multiple bounds on the same column unless explicitly replaced, separates `WHERE` from `HAVING`, strips transient `ORDER BY`/`LIMIT` when transitioning from a list/top-N turn into an aggregate over the filtered population (unless ranking explicitly carried), and uses **SQLGlot AST** parsing/reconstruction when needed — **never** regex string rewriting.
- Preserves existing `ConversationManager` & `ContextResolver` public contracts so `test_integrated_pipeline.py` stays green while powering `/workspaces/{workspace_id}/conversations/*` and optional `conversation_id` on `/query`.

### D. Compact Context & Clarification Persistence ([prompt_builder.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/llm/prompt_builder.py), [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py))
- `PromptBuilder` incorporates compact current `QueryIR`, relevant recent messages (capped `<= 2`), pending clarification, and active schema within the `4096`-token budget (never sending unbounded history).
- Conversation endpoints added to `main.py`:
  - `POST /workspaces/{workspace_id}/conversations`
  - `GET /workspaces/{workspace_id}/conversations`
  - `GET /workspaces/{workspace_id}/conversations/{conversation_id}`
  - `POST /workspaces/{workspace_id}/conversations/{conversation_id}/messages`
  - `POST /workspaces/{workspace_id}/conversations/{conversation_id}/reset`
  - `DELETE /workspaces/{workspace_id}/conversations/{conversation_id}`
  - `GET /workspaces/{workspace_id}/conversations/{conversation_id}/state`
  - Plus optional `conversation_id` and `expected_revision` on `POST /query` with backward compatibility.

### E. Minimal Frontend Conversational UI ([api.js](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/frontend/src/services/api.js), [App.jsx](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/frontend/src/App.jsx))
- Add API client methods for conversation CRUD, messages, state, and reset.
- Add minimal conversational controls in `App.jsx` (select/create/delete conversation, reset query context, show message history, submit follow-up messages, render clarifications & confirm actions, display SQL + results).

---

## 5. Files Requiring Modification / Creation

| File | Action | Purpose |
|---|---|---|
| `backend/storage/registry.py` | Modify | Additive `conversations`, `conversation_messages`, `conversation_states` tables + workspace-scoped atomic persistence & optimistic revision checks |
| `backend/conversation/dialogue_state.py` | Create | `DialogueState`, `PendingClarification`, `QueryIRPatchOp`, schema/relationship invalidation, reference resolution |
| `backend/conversation/ir_updater.py` | Create | Follow-up classifier + AST/IR updater (filters, projections, ordering, limits, aggregations, grouping, HAVING, resets) |
| `backend/conversation/context_resolver.py` | Modify | SQLGlot-AST `WHERE` inspection replacing regex `AND` split while maintaining backward compatibility |
| `backend/conversation/conversation_manager.py` | Modify | Support persistent backing / multi-signal follow-up delegation cleanly |
| `backend/intelligence/query_planner.py` | Modify | Support planning & validating pre-built / updated conversational `QueryIR` |
| `backend/llm/prompt_builder.py` | Modify | Compact prioritized conversational context (`QueryIR`, recent turns, clarification) within 4096-token budget |
| `backend/main.py` | Modify | Conversation lifecycle APIs, conversational `/query` support, persisted clarification resolution, schema invalidation, optimistic concurrency |
| `frontend/src/services/api.js` | Modify | Conversation lifecycle & messaging API helpers |
| `frontend/src/App.jsx` | Modify | Minimal conversational sidebar/bar, message history, reset context button, clarification flow |
| `backend/tests/test_phase6_conversational.py` | Create | Comprehensive automated Phase 6 test suite (94+ checklist cases) |
| `docs/phase-reports/PHASE_6_COMPLETION_REPORT.md` | Create | Final Phase 6 verification & results report |
