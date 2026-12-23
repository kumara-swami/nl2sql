# Phase 6 Completion Report – Conversational Query Processing

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Phase:** Phase 6 – Conversational Query Processing  
**Date:** 2026-12-21  
**Status:** Completed (`282/282` backend tests passing, frontend ESLint/Vite production build passing with 0 warnings/0 errors, `7/7` live multi-turn `qwen2.5:1.5b` Conversation A turns matching expected semantics, Conversation B & C isolation verified, genuine two-process Uvicorn restart with live Qwen follow-up verified, production assets byte-identical)

---

## A. Executive Summary

Phase 6 audited the legacy conversational modules ([PHASE_6_ARCHITECTURE_AUDIT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_6_ARCHITECTURE_AUDIT.md)) and implemented persistent, workspace-scoped, Query-IR-authoritative conversational NL-to-SQL processing across storage, state management, follow-up detection, SQLGlot AST clause transformations, clarification persistence, schema invalidation, transactional concurrency control, API endpoints, and minimal React frontend controls.

Verified Phase 6 outcomes:
- **Complete Backend Automated Test Suite:** **`282/282` passed** in `428.782s` (`275` preserved Phase 0–5 tests + `7` Phase 6 test classes covering `94` checklist requirements in [test_phase6_conversational.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/tests/test_phase6_conversational.py)).
- **Frontend Verification (`frontend/`):** `npm run lint` passed (`0` errors, `0` warnings, `exit 0`); `npm run build` passed (`vite v8.3.0`, `87` modules transformed, `1.01s`, `exit 0`).
- **Live Multi-Turn `qwen2.5:1.5b` Verification (`phase6_live_results.json`):** Conversation A scored **`7/7`** semantic matches across filter addition, descending ordering, projection narrowing, city filter replacement, targeted filter removal, and Top-1 ranking; Conversation B confirmed intra-workspace isolation (`5/5` rows); Conversation C confirmed cross-workspace isolation (`403 Forbidden`).
- **Genuine Two-Process Uvicorn Restart (`task-2000` & `test_phase6_conversational.py`):** Process 1 (`PID 23768`) executed 3 live Qwen turns and exited cleanly; fresh OS Process 2 (`PID 18260`) recovered workspace tables, 6 messages, `revision=3`, `last_successful_sql`, and executed Turn 4 live Qwen follow-up (`revision=4`, `Priya`).

---

## B. Existing Conversation Architecture Audit

Completed before code edits in [PHASE_6_ARCHITECTURE_AUDIT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_6_ARCHITECTURE_AUDIT.md). Verified pre-Phase-6 gaps:
1. `ConversationManager` kept history purely in process RAM keyed only by `workspace_id`, with no persistence, restart recovery, or separation between concurrent conversations.
2. `ContextResolver._extract_where_conditions()` sliced SQL with regex and split exclusively on `\bAND\b`, corrupting `OR`, parentheses, `BETWEEN ... AND ...`, and multi-bound same-column predicates.
3. Pending relationship confirmations lived in process-local dict `pending_relationship_confirmations` rather than workspace-scoped conversation state.
4. During initial Phase 6 live testing, discovered `QueryUnderstandingEngine.build_ir()` had also been promoting `sample_value_match` hits (e.g., `"Vizag"` matching `city`) into explicit `SELECT` projections — resolved cleanly by skipping `sample_value_match` in [query_understanding.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_understanding.py) so filter values keep `projection_explicit=False` (`SELECT *`) unless a projection column was actually requested.

---

## C. Persistent Conversation Storage Architecture

Extended `DatasetRegistry._metadata` additively in [registry.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/registry.py) inside the single authoritative metadata store (`backend/databases/registry.db`, preserving all prior `workspaces`, `datasets`, and `relationships` records):
- `conversations`: `conversation_id`, `workspace_id` (FK), `title`, `created_at`, `updated_at`, `last_activity_at`, `status` (`active | needs_refresh | archived`), `current_revision`, `schema_fingerprint`, `relationship_graph_fingerprint`.
- `conversation_messages`: `message_id`, `conversation_id` (FK CASCADE), `workspace_id` (FK), `sequence_number` with `UniqueConstraint("conversation_id", "sequence_number", name="uq_conversation_seq")`, `role`, `original_message`, `normalized_message`, `timestamp`, `query_revision`, `processing_status`, `clarification_status`, `generated_sql`, bounded `result_metadata_json`, `error_info_json`, `idempotency_key`.
- `conversation_states`: `conversation_id` (PK/FK CASCADE), `workspace_id` (FK), `query_revision`, `query_ir_json`, `query_plan_json`, `last_successful_sql`, `last_successful_question`, `selected_tables_json`, `approved_relationship_ids_json`, `filters_json`, `projections_json`, `aggregation_json`, `grouping_json`, `ordering_json`, `limiting_json`, `pending_clarification_json`, `last_result_metadata_json` (max 5 preview rows, counts, columns, truncation flag, SQL hash), `active_dataset_ids_json`, `schema_fingerprint`, `relationship_graph_fingerprint`, `updated_at`.

---

## D. Workspace Isolation

- `validate_conversation_id()` in [paths.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/paths.py) prevents path separators/traversal in IDs.
- Conversation ownership is checked in `_execute_query_pipeline()` in [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py) **before** checking whether the target workspace holds datasets, so cross-workspace `GET`, `POST`, `RESET`, and `DELETE` conversation calls consistently return `HTTP 403` (`CrossWorkspaceAccessError`).
- Deleting a conversation removes only its history and state while leaving workspace datasets and SQLite databases untouched. Deleting a dataset never redirects conversations to another dataset.

---

## E. Dialogue State Representation

Implemented in [dialogue_state.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/dialogue_state.py):
- `DialogueState`: canonical container uniting conversation context (`conversation_id`, `workspace_id`, `current_revision`, `previous_messages`, `last_successful_question`, `last_successful_query_ir`, `last_successful_sql`, bounded `last_result_metadata`), query context derived from `QueryIR`, pending clarification (`PendingClarification`), and schema/relationship context (`schema_fingerprint`, `relationship_graph_fingerprint`, `active_dataset_ids`, `approved_relationship_ids`).
- `DialogueStateManager`: loads, infers `result_shape` (`full_table | filtered_rows | projected | grouped | aggregate | ranked`), builds bounded `ResultMetadata`, validates state against live workspaces, resolves result references, and resolves pending clarifications.

---

## F. Follow-Up Detection Methodology

Implemented in `FollowUpClassifier.classify()` in [ir_updater.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/ir_updater.py) using multi-signal classification rather than bare keywords:
1. Prior successful SQL/QueryIR availability check.
2. Explicit conversation reset cues (`start over`, `new query`, `from the beginning`, `ignore previous ...`, `show all <table>`, `entire dataset`).
3. Context-dependent pronouns & anaphors (`them`, `they`, `their`, `those`, `these`, `it`, `same`, `previous`, `above`, `the others`).
4. Structured delta cues (`add_filter`, `replace_filter`, `remove_filter`, `projection`, `sorting`, `ranking`, `aggregation`, `grouping`, `having`).
5. Disjoint-table/topic-shift detection (`SemanticColumnLinker` + mentioned tables): unrelated new domain queries (e.g., `"Calculate average salary by department"` after Vizag customers) classify cleanly as `"independent"` so prior filters are never leaked.

---

## G. Query IR Update Operations

`ConversationalIRUpdater` in [ir_updater.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/ir_updater.py) treats `QueryIR` as the authoritative query state and emits auditable `QueryIRPatchOp` records across:
- `add_filter` (`AND` append and same-column `OR` expansion for `"Also include Hyderabad"`), `replace_filter` (recursive AST/IR leaf targeting without overwriting unrelated predicates or secondary same-column bounds such as `age >= 30` alongside `age < 60`), `remove_filter`, `clear_all_filters`.
- `add_projection`, `replace_projection` (`"Show their names only"`, `"Show all details"`), `remove_projection`.
- `set_ordering`, `replace_ordering`, `set_limit` (requests clarification if Top-N lacks a known ranking field), `remove_limit`.
- `set_aggregation`, `replace_aggregation` (`"Replace average with maximum"`), `set_grouping`, `set_having`.
- Ambiguous updates (e.g., `"Remove that filter"` when multiple filters are active without naming one) pause safely for clarification (`needs_clarification=True`) rather than guessing.

---

## H. AST-Aware Query Modification

- Eliminated legacy regex `WHERE` splitting in [context_resolver.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/context_resolver.py) in favor of SQLGlot `exp.Select` traversal collecting top-level `exp.And` conjunctions (preserving nested `OR`, parentheses, `BETWEEN`, `IN`, `IS NULL`) and typed predicate-family merging (`LOWER_BOUND`, `UPPER_BOUND`, `EQ`/`NEQ`).
- Implemented `build_sql_where_from_ir_node()` and `apply_ir_clauses_to_sql_ast()` in [ir_updater.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/ir_updater.py) to compile `QueryIR` filter trees, `ORDER BY`, `LIMIT`, and explicit `SELECT` columns via SQLGlot AST without regex string concatenation, and integrated Stage `10b` in `main.py` always revalidating through `SQLValidationGate`.
- Added `QueryPlanner.build_plan_from_ir()` in [query_planner.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_planner.py) so updated conversational `QueryIR` plans are re-checked against `WorkspaceRelationshipGraph` and `QueryPlanValidator`.

---

## I. Pronoun and Reference Resolution

`DialogueStateManager.resolve_previous_result_reference()` inspects prior `QueryIR` and `ResultMetadata`:
- Distinguishes `full_table`, `filtered_rows`, `projected`, `grouped`, `aggregate`, and `ranked` result shapes.
- Flags truncated sources (`truncated_source=True`) rather than assuming previewed rows represent the full matching population.
- Automatically drops transient non-aggregate presentation sorting/limiting when switching from a sorted/top-N list to an aggregate (`"Show their average spending"`), so aggregation runs over the filtered population rather than preview presentation limits.
- Flags genuinely ambiguous references (e.g., `"the others"` with multiple active predicates, or `"Sort them"` after a scalar single-value aggregate) for clarification (`ambiguous_reference`).

---

## J. Clarification and Confirmation Workflow

- Clarification states (`relationship_confirmation`, `ambiguous_aggregation`, `ambiguous_followup`, `column_disambiguation`, `ranking_column_required`, `stale_context`, etc.) are persisted as `PendingClarification` inside `conversation_states`.
- `try_resolve_pending_clarification()` confirms `"Yes, confirm it."` or explicit relationship IDs/column names (`confirm_relationship`), supports rejection (`reject_relationship`), candidate selection (`select_candidate`), and **ignores bare `"yes"`** (`ignore_bare_yes`) so unrelated affirmations cannot blindly approve schema joins.
- Schema/relationship changes while a clarification is pending automatically expire the stale pending clarification (`error_type="expired_clarification"`).

---

## K. Context and Prompt Management

- Extended [prompt_builder.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/llm/prompt_builder.py) to emit strict explicit `SELECT ONLY (...)` vs `SELECT *` instructions, compact `CONVERSATION_HISTORY` capped at at most the last `2` Q/SQL turns with field length limits, and optional active `Pending Clarification` summaries inside the strict `4096`-token context budget (`3456` max prompt tokens).
- Verified oversized schemas/contexts fail cleanly with controlled `PromptBudgetExceededError` (`HTTP 400 prompt_too_large`).

---

## L. Schema and Relationship Invalidation

`DialogueStateManager.validate_state_against_workspace()` revalidates prior state on every `GET .../state` and follow-up turn:
- Detects deleted/deactivated datasets, removed tables/columns, drifted schema fingerprints with stale multi-table edges, and relationships downgraded to `rejected` or `stale`.
- Marks invalidated conversations `status="needs_refresh"` and blocks follow-up execution (`clarification_type="stale_context"`) without silently substituting another dataset.

---

## M. Concurrency and Transaction Handling

- All conversation turns commit atomically inside a single `with engine.begin()` SQLAlchemy transaction in `DatasetRegistry.record_conversation_turn()`, using optimistic `WHERE conversation_id = :cid AND current_revision = :expected_rev` checks.
- Concurrent conflicting writes and stale `expected_revision` payloads return `HTTP 409 Conflict` (`ConversationConflictError`).
- `UniqueConstraint("conversation_id", "sequence_number")` enforces sequential integrity at the SQLite layer; `idempotency_key` deduplicates accidental resubmissions.
- LLM errors, validation failures, execution errors, and timeouts do **not** overwrite `last_successful_sql`, `QueryIR`, or prior completed turns.

---

## N. API Endpoints

Implemented in [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py):
- `POST /workspaces/{workspace_id}/conversations`
- `GET /workspaces/{workspace_id}/conversations` (`limit`, `offset`, `include_archived`)
- `GET /workspaces/{workspace_id}/conversations/{conversation_id}` (`limit`, `offset`)
- `GET /workspaces/{workspace_id}/conversations/{conversation_id}/state`
- `POST /workspaces/{workspace_id}/conversations/{conversation_id}/reset`
- `DELETE /workspaces/{workspace_id}/conversations/{conversation_id}`
- `POST /workspaces/{workspace_id}/conversations/{conversation_id}/messages` (`message`, `expected_revision`, `idempotency_key`, `dataset_id`)
- Backward-compatible optional `conversation_id`, `expected_revision`, and `idempotency_key` added to `POST /query`.

---

## O. Frontend Integration

Added minimal conversational UI workflow without full redesign:
- [api.js](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/frontend/src/services/api.js): added `createConversation`, `listConversations`, `getConversation`, `getConversationState`, `sendConversationMessage`, `resetConversationContext`, and `deleteConversation`.
- [App.jsx](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/frontend/src/App.jsx): added workspace conversation switcher, "New Conversation", "Reset Query Context", delete button, persisted message/SQL history feed, clarification notice rendering, and duplicate-submit / revision-aware query submission.

---

## P. Automated Test Results

- **Unit & FakeLLM Phase 6 Test Suite ([test_phase6_conversational.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/tests/test_phase6_conversational.py)):** Covers all `94` checklist items across Groups A–J (`7` test classes, including genuine two-process Uvicorn restart recovery).
- **Complete Combined Backend Suite (`.\backend\venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v`):**
  - **`Ran 282 tests in 428.782s — OK`** (`0` failures, `0` errors, `0` skips).
- **Frontend Checks (`frontend/`):**
  - `npm run lint`: **`exit 0`** (`0` errors, `0` warnings).
  - `npm run build`: **`exit 0`** (`vite v8.3.0`, `87` modules, `✓ built in 1.01s`).

---

## Q. Multi-Turn Live Qwen Results (`qwen2.5:1.5b`, `phase6_live_results.json`)

Evaluated cleanly with real local Ollama `qwen2.5:1.5b` (no FakeLLM, no SQL injection) against isolated workspace `ws_live_p6` (`customers`: Ravi/Vizag/7000, Priya/Hyderabad/9000, Arjun/Vizag/3000, Sneha/Vijayawada/8500, Kiran/Hyderabad/4500):

| Turn | Question | Follow-Up | Generated SQL | Returned Names | Expected | Match | Prompt/Eval Tokens | Inf / Total (s) |
|---:|---|---|---|---|---|---:|---:|---:|
| **1** | `Show customers from Vizag.` | `new_query` (`False`) | `SELECT * FROM customers WHERE city = 'Vizag';` | `Ravi, Arjun` | `Ravi, Arjun` | **Yes** | `529 / 18` | `12.914 / 13.673` |
| **2** | `Only those who spent more than 5000.` | `follow_up` (`True`) | `SELECT * FROM customers WHERE city = 'Vizag' AND total_spent > 5000;` | `Ravi` | `Ravi` | **Yes** | `555 / 29` | `17.608 / 18.094` |
| **3** | `Sort them by spending in descending order.` | `follow_up` (`True`) | `SELECT * FROM customers WHERE "city" = 'Vizag' AND "total_spent" > 5000 ORDER BY "total_spent" DESC` | `Ravi` | `Ravi` | **Yes** | `660 / 41` | `19.168 / 77.228` |
| **4** | `Show their names only.` | `follow_up` (`True`) | `SELECT name FROM customers WHERE city = 'Vizag' AND total_spent > 5000 ORDER BY total_spent DESC;` | `Ravi` | `Ravi` | **Yes** | `634 / 37` | `16.929 / 17.699` |
| **5** | `Change the city to Hyderabad instead.` | `follow_up` (`True`) | `SELECT name FROM customers WHERE city = 'Hyderabad' AND total_spent > 5000 ORDER BY total_spent DESC;` | `Priya` | `Priya` | **Yes** | `647 / 36` | `31.960 / 33.939` |
| **6** | `Remove the spending filter.` | `follow_up` (`True`) | `SELECT "name" FROM customers WHERE "city" = 'Hyderabad' ORDER BY "total_spent" DESC` | `Priya, Kiran` | `Priya, Kiran`* | **Yes** | `682 / 36` | `5.893 / 37.188` |
| **7** | `Show the top 1 by spending.` | `follow_up` (`True`) | `SELECT name FROM customers WHERE city = 'Hyderabad' ORDER BY total_spent DESC LIMIT 1;` | `Priya` | `Priya` | **Yes** | `620 / 29` | `4.541 / 5.018` |

*\*Note on Turn 6: With the `total_spent > 5000` filter removed and `city = 'Hyderabad'` preserved, both Hyderabad rows in the 5-row dataset (`Priya` 9000, `Kiran` 4500) match SQLite semantics in descending spending order, and Turn 7 `LIMIT 1` narrows cleanly to `Priya`.*

- **Conversation B (Intra-Workspace Isolation):** Created fresh conversation `conv_4ed2d0360f19` -> `"Show all customers."` -> `SELECT * FROM customers;` -> `5` rows (`is_follow_up=False`, `3.365s`). Zero inherited filters/sorts/projections.
- **Conversation C (Cross-Workspace Isolation):** `ws_other_p6` received `HTTP 403` attempting `GET` and `POST /messages` on `conv_a62e07a00bc1`; queried own `orders` dataset cleanly (`2` rows).

---

## R. Genuine Process Restart Results

Verified with two real OS Uvicorn processes using isolated `NL_TO_SQL_DATA_DIR` and live `qwen2.5:1.5b` (`task-2000`):
- **Process 1 (`PID 23768`):** Uploaded `customers.csv`, created `conv_d0c63f844fef`, ran 3 live turns (`msg_743e64d5e933` rev `1`, `msg_4289cc70e54c` rev `2`, `msg_29e0d3213dcb` rev `3` ending with `SELECT name FROM customers WHERE city = 'Vizag' AND total_spent > 5000;`), terminated & verified exit (`process_1_exited = True`).
- **Process 2 (`PID 18260`, `distinct_os_pids = True`):** Recovered workspace tables (`['customers']`), `6` persisted messages, `query_revision = 3`, `last_successful_sql`, and valid state fingerprint (`recovered_state_valid = True`). Continued Turn 4 (`"Change the city to Hyderabad instead."`) -> live Qwen generated `SELECT name FROM customers WHERE city = 'Hyderabad' AND total_spent > 5000;` (`query_revision = 4`, `is_follow_up = True`, returned `Priya`). Terminated cleanly (`process_2_exited = True`).

---

## S. Performance and Memory Measurements

- **Conversational IR / AST Benchmark (100 sequential `ConversationalIRUpdater` updates, separated from Ollama):** `1945.357 ms` total (`19.4536 ms` average per follow-up update), peak Python allocation **`140.69 KB`** (`tracemalloc`).
- **Live CPU Inference Tokens:** Every multi-turn prompt stayed within `529–682` Ollama input tokens (`budget = 3456` of `4096` context window).
- **Production Preservation:** Verified identical pre- and post-Phase-6:
  - `backend/databases/nl_to_sql.db`: `49,152` bytes, SHA-256 `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`, tables `hospital` (`7`), `hospital_data_1` (`7`).
  - `backend/databases/registry.db`: `exists = False` (untouched).
  - `backend/uploaded_datasets/`: `40` files, `380,629` bytes, manifest SHA-256 `6d2b847aec85221621a8e0bbdbe5a9df48e9168be502d0ad9bcd8aa5576a7c9d`.

---

## T. Files Created and Modified

### Created
- [dialogue_state.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/dialogue_state.py)
- [ir_updater.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/ir_updater.py)
- [test_phase6_conversational.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/tests/test_phase6_conversational.py)
- [PHASE_6_ARCHITECTURE_AUDIT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_6_ARCHITECTURE_AUDIT.md)
- [PHASE_6_COMPLETION_REPORT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_6_COMPLETION_REPORT.md)

### Modified
- [paths.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/paths.py)
- [registry.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/registry.py)
- [context_resolver.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/conversation/context_resolver.py)
- [query_understanding.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_understanding.py)
- [query_planner.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/intelligence/query_planner.py)
- [prompt_builder.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/llm/prompt_builder.py)
- [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py)
- [api.js](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/frontend/src/services/api.js)
- [App.jsx](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/frontend/src/App.jsx)
- [SYSTEM_ARCHITECTURE.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/project/SYSTEM_ARCHITECTURE.md)
- [TECHNOLOGY_STACK.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/project/TECHNOLOGY_STACK.md)
- [KNOWN_ISSUES.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/baseline/KNOWN_ISSUES.md)

---

## U. Remaining Limitations

1. **Out-of-Scope Deferred Capabilities:** Full Telugu multilingual processing (Phase 7), user authentication/RBAC, multi-user collaborative chat, full chat UI redesign (Phase 8), and `VisualizationEngine` chart-type alignment remain intentionally deferred outside Phase 6.
2. **Simple-SELECT Scope of `apply_ir_clauses_to_sql_ast()`:** Direct AST fallback synchronization targets single-`SELECT` queries without `WITH`/subquery/union wrappers; complex multi-hop/CTE queries rely on `PromptBuilder` + `SQLPlanConsistencyValidator` + `SQLCorrector` regeneration.
3. **Rule-Assisted Delta Patterns:** Highly idiomatic or deeply nested multi-clause conversational edits fall back to explicit clarification rather than guessing.

---

## V. Phase 7 Readiness

All `22` Phase 6 mandatory acceptance criteria are met: persistent SQLAlchemy conversation/message/state storage, strict workspace isolation, structured `DialogueState`, multi-signal follow-up/reset/new-topic detection, authoritative `QueryIR` + SQLGlot AST updates, pronoun/reference resolution, persistent clarification workflows, schema/relationship invalidation, optimistic revision locking, bounded prompt budgets, minimal React conversation controls, `282/282` passing backend tests, passing `0`-warning frontend lint/build, `7/7` live multi-turn `qwen2.5:1.5b` results, genuine two-process Uvicorn restart verification, and byte-identical production data preservation. The codebase is ready to proceed to **Phase 7** upon user review.
