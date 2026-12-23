# System Architecture (Updated After Phase 7)

This document reflects the **actual implemented architecture** verified in the source code after Phase 7 completion.

## High-Level Data Flow

```text
React Frontend (frontend/src/App.jsx, services/api.js, components/QueryInput.jsx, components/DatasetUpload.jsx)
    │  [Calls /upload, /schema, /query and /workspaces/{id}/conversations/*;
    │   optional preferred_language selector (Auto / en / te / mixed),
    │   detected/response language badge, conversation switcher, reset context, clarifications]
    ▼
FastAPI Backend (backend/main.py)
    ├── Workspace, Dataset, Relationship & Conversation APIs
    │     ├── GET/POST /workspaces, /workspaces/{id}, /workspaces/{id}/select
    │     ├── GET /workspaces/{id}/relationships, POST .../confirm, POST .../reject
    │     ├── POST/GET /workspaces/{id}/conversations, GET/DELETE /workspaces/{id}/conversations/{cid}
    │     ├── GET /workspaces/{id}/conversations/{cid}/state, POST .../reset, POST .../messages
    │     ├── GET /datasets, /datasets/{id}, /datasets/{id}/schema, /datasets/{id}/profile
    │     └── DELETE /datasets/{id} (soft-delete), POST /datasets/{id}/restore
    │
    ├── POST /upload & /upload-multiple
    │     ├── dataset/config.py           ──► central DatasetConfig (25 MB, 100k rows, 200 cols, 20 sheets)
    │     ├── dataset/uploader.py         ──► streaming unique filename save + rollback cleanup
    │     ├── dataset/validator.py        ──► magic-bytes/archive/CSV syntax/sheet validation
    │     ├── dataset/column_normalizer.py──► duplicate/empty/reserved-keyword SQL-safe column names
    │     ├── dataset/processor.py        ──► pandas DataFrame (.csv/.xlsx/.xls), NULL missing-value policy, profile
    │     ├── database/database_manager.py──► per-workspace SQLite DB (default preserves nl_to_sql.db)
    │     ├── storage/registry.py         ──► persistent SQLAlchemy registry (backend/databases/registry.db: workspaces, datasets, relationships, conversations [with preferred_language & last_detected_language], conversation_messages [with source_language], conversation_states)
    │     └── storage/schema_recovery.py  ──► restart recovery & physical consistency validation
    │
    └── POST /query & POST /workspaces/{id}/conversations/{cid}/messages
          ├── storage/schema_recovery.py        ──► recovers authoritative DB path, schema, allowed active tables
          ├── language/language_detector.py     ──► detects en / te / mixed / transliterated_te / unknown + contextual short replies
          ├── language/multilingual_normalizer.py ──► NFC + Telugu digits + suffix stripping + SOV->SVO normalization + candidate value ambiguity check
          ├── language/query_processor.py       ──► semantic_hints + multilingual metadata
          ├── language/localization.py          ──► localized clarification/error formatting preserving SQL identifiers
          ├── conversation/dialogue_state.py    ──► persisted DialogueState, schema/relationship invalidation, bilingual result reference resolution
          ├── conversation/ir_updater.py        ──► FollowUpClassifier & ConversationalIRUpdater (authoritative QueryIR updates + Telugu/English follow-ups)
          ├── conversation/context_resolver.py  ──► SQLGlot-AST WHERE splitting & predicate-family merging (backward compatible)
          ├── schema/schema_manager.py          ──► LLM schema text
          ├── intelligence/semantic_linker.py   ──► bilingual token expansion + unclamped table-context ranking
          ├── intelligence/relationship_discovery.py & relationship_graph.py
          ├── intelligence/intent_classifier.py & query_understanding.py (convergent QueryIR engine across en/te/mixed/translit)
          ├── intelligence/question_analyzer.py, query_planner.py (v3 + build_plan_from_ir), query_plan_validator.py
          ├── llm/prompt_builder.py             ──► SOURCE_LANGUAGE, NORMALIZED_QUERY, bounded turns, 4096 num_ctx
          ├── llm/qwen_client.py + sql/sql_generator.py ──► Ollama http://localhost:11434 (qwen2.5:1.5b)
          ├── main.py normalization + SQLValidationGate (deep AST read-only, complexity bounds, canonical Boolean AST & IN/OR equivalence, Case A/B/C HAVING/GROUP BY checks, AST JOIN check) + SQLCorrector + AST IR alignment (revalidated)
          ├── database/query_executor.py        ──► Hardened SQLite (URI mode=ro, PRAGMA query_only=ON, enable_load_extension(False), allow/deny authorizer, set_progress_handler timeout, AST :p_k parameterization, bounded fetchmany(1000+1), semaphore)
          ├── verification/result_verifier.py + answer_generator.py (en/te/mixed summaries)
          ├── result/result_processor.py        ──► AST-aware result classification + row counts
          ├── evaluation/evaluator.py           ──► QueryEvaluator with separated modes + per-language/macro-avg metrics
          ├── explanation/sql_explainer.py      ──► AST-based English, Telugu & Mixed SQL explanation
          └── visualization/visualization_engine.py
```

## Actual Architecture Diagram

```mermaid
flowchart TD
    UI["React Frontend (App.jsx, api.js)\nWorkspace/multi-table compatible"]
    API["FastAPI Backend (backend/main.py)\nAuthoritative Registry + Recovery"]

    UI -->|"GET /schema, POST /upload, POST /query"| API

    subgraph Registry["Persistent Storage & Recovery (backend/storage/)"]
        REG["DatasetRegistry (registry.db)\nworkspaces + datasets metadata"]
        REC["recover_workspace_state()\nConsistency + allowed_tables scoping"]
        REG <--> REC
    end

    subgraph Ingestion["Validated Dataset Ingestion (backend/dataset/)"]
        UP["uploader.py (streaming save + cleanup)"]
        VALF["validator.py (signature + syntax + sheet checks)"]
        NORM["column_normalizer.py (dups/empty/keywords)"]
        PR["processor.py (CSV/XLSX/XLS + profiling)"]
        DBM["database_manager.py (per-workspace SQLite)"]
        UP --> VALF --> NORM --> PR --> DBM
    end

    API -->|"Upload & Lifecycle Routes"| UP
    DBM -->|"Registers dataset + table_name"| REG
    API -->|"/schema & /query recovery"| REC

    subgraph Workspaces["Isolated SQLite Storage"]
        WSDEF["Default Workspace DB\n(backend/databases/nl_to_sql.db)"]
        WSISO["Workspace DBs\n(backend/databases/workspaces/<ws_id>.db)"]
    end

    DBM --> WSDEF
    DBM --> WSISO

    subgraph QueryPipe["POST /query Pipeline"]
        QP["QueryProcessor + Per-Workspace ConversationManager"]
        CR["ContextResolver -> IntentClassifier + QueryUnderstandingEngine (QueryIR) -> QueryPlanner -> QueryPlanValidator"]
        PB["PromptBuilder (4096-token budget, IR-grounded) -> QwenClient (qwen2.5:1.5b)"]
        VAL["SQLValidationGate (Schema + Semantic + Relationship + SQLPlanConsistencyValidator) + SQLCorrector"]
        EXEC["QueryExecutor (read-only) -> Verifier -> AST ResultProcessor -> Explainer -> Viz"]
        QP --> CR --> PB --> VAL --> EXEC
    end

    API -->|"/query with scoped schema & approved graph"| QP
    REC -.->|"Verified active DB path"| EXEC
```

## Key Architectural Guarantees Added in Phase 2 & Phase 3

1. **Authoritative Persistence:** `backend/databases/registry.db` tracks workspaces, uploaded datasets, and workspace relationship decisions (`relationships` table) persistently using SQLAlchemy `NullPool`. Restarts recover workspace DB paths, active tables, schemas, column mappings, and relationship states automatically via `recover_workspace_state()`.
2. **Workspace Isolation:** Each workspace owns an isolated SQLite database file (`backend/databases/workspaces/<workspace_id>.db`, while `default` preserves `backend/databases/nl_to_sql.db`). Cross-workspace `dataset_id` access is rejected with HTTP `403`, and schemas/SQL validation strictly scope to `allowed_tables` in the target workspace.
3. **Soft Delete & Consistency Verification:** Deleting a dataset marks it `deleted` in `registry.db`, excluding it from schema extraction and queries while preserving physical tables for restore (`POST /datasets/{id}/restore`). Missing physical DBs or tables are surfaced explicitly as recovery errors (`HTTP 409`).
4. **Explainable Schema Intelligence & Safe Multi-Hop Joins:** `RelationshipDiscoveryEngine` combines declared foreign keys with multi-evidence scoring (token/synonym similarity, type compatibility, separate exact vs. case-folded value overlap, uniqueness, cardinality, NULL health), keeping inferred links unverified (`status="suggested"`) until user confirmation. `WorkspaceRelationshipGraph` separates approved vs. suggested/rejected/stale edges, plans multi-hop JOIN paths with ambiguity detection, and `SQLValidationGate` rejects unapproved or mismatched JOINs at the AST level before execution.
5. **Defense-in-Depth SQL Execution Security (Phase 5):** Centralized `ExecutionSecurityConfig`, workspace ID/path containment checks, AST complexity limits, SQLite URI `mode=ro`, `PRAGMA query_only=ON`, strict allow/deny SQLite authorizer (table allowlist, `sqlite_*`/view/function blocking), monotonic `set_progress_handler` execution timeouts, bounded incremental fetching (`max_rows=1000`, `max_columns=100`), `:p_k` literal parameterization, concurrency semaphore, and path-redacted structured API errors.
6. **Persistent Workspace-Scoped Conversational Query Processing (Phase 6):** `DatasetRegistry` persists `conversations`, `conversation_messages` (unique `(conversation_id, sequence_number)`), and `conversation_states` (with `QueryIR` as authoritative state, bounded `ResultMetadata`, and persisted `PendingClarification`) under optimistic `current_revision` locking (`HTTP 409` on conflict) and `idempotency_key` deduplication. Schema/dataset/relationship mutations invalidate stale query states cleanly across genuine Uvicorn restarts.
