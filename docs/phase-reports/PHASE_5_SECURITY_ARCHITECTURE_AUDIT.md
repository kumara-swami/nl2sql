# Phase 5 – Security Architecture Audit (Task A)

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-21  
**Scope:** Read-only pre-implementation audit of SQL validation, workspace/path authorization, SQLite execution, resource limits, correction loops, and API error handling before Phase 5 code changes.

---

## 1. Existing Execution Pipeline & Trusted Flow

```text
POST /query (backend/main.py)
  ├─► DatasetRegistry + recover_workspace_state() (backend/storage/registry.py, schema_recovery.py)
  │     └─► Resolves workspace database_path & allowed active_tables -> active_schema
  ├─► QueryProcessor / ContextResolver / QuestionAnalyzer / QueryPlanner / QueryPlanValidator
  ├─► PromptBuilder ─► QwenClient (qwen2.5:1.5b via Ollama) / SQLGenerator
  ├─► SQLValidationGate (backend/sql/sql_validation_gate.py)
  │     ├─► 1. SQLValidator.validate()              (SQLGlot single-statement parse)
  │     ├─► 2. SQLValidator.is_read_only()          (isinstance Select/Union only)
  │     ├─► 3. SQLValidator.validate_schema()       (schema tables/columns/CTEs/aliases)
  │     ├─► 4. SQLValidator.validate_relationships()(AST JOIN edge allowlist)
  │     ├─► 5. SQLValidator.validate_semantic_constraints()
  │     └─► 6. SQLPlanConsistencyValidator.validate()
  ├─► SQLCorrector + deterministic repairs (7b table, 7c Boolean, 8 projection, 9/10 follow-up)
  │     └─► Every repair re-runs SQLValidationGate.validate()
  └─► QueryExecutor(target_db_path).execute(generated_sql) (backend/database/query_executor.py)
        └─► sqlite3.connect(path) -> set_authorizer(denied actions) -> fetchmany(max_rows + 1)
```

---

## 2. Direct Audit Findings Against Task A Checklist (1–17)

1. **How generated SQL reaches executor:** Through `QueryExecutor(str(target_db_path)).execute(generated_sql)` in `backend/main.py:3637-3643`. `QueryExecutor` can also be invoked directly by unit tests or future callers.
2. **Does every execution in `/query` pass through `SQLValidationGate`?** Yes (`gate_valid` guard at `main.py:3589`).
3. **Is corrected SQL always revalidated?** Yes: `SQLCorrector` calls `gate.validate()`, and deterministic repair stages `7b`, `7c`, `8`, `9`, and `10` each call `validation_gate.validate()` before accepting. However, `QueryExecutor` itself trusts callers blindly if invoked directly without `SQLValidationGate`.
4. **How SQLite connections are created:** `sqlite3.connect(self.database_path, timeout=self.timeout)` using plain file path (writable mode, non-URI).
5. **Read-only URI mode:** **MISSING.** Connections do not use `mode=ro` URI opening.
6. **SQLite authorizer configured:** **PARTIAL.** `_authorizer` denies 25 write/DDL/ATTACH/PRAGMA actions and returns `SQLITE_OK` for all other actions (including arbitrary `SQLITE_READ` tables, internal `sqlite_*` tables, transactions/savepoints, and dangerous functions like `load_extension`/`readfile`/`writefile`).
7. **`PRAGMA query_only=ON`:** **MISSING.**
8. **Execution timeout enforced:** **MISSING / BUG.** `sqlite3.connect(..., timeout=10.0)` only sets the SQLite busy-lock wait duration, NOT query execution time. Cartesian joins or infinite recursive CTEs (`WITH RECURSIVE ...`) run indefinitely.
9. **Progress handlers used:** **MISSING.** `sqlite3.Connection.set_progress_handler()` is never called.
10. **Row limits enforced at execution time:** `max_rows = 1000` is enforced incrementally via `cursor.fetchmany(self.max_rows + 1)` (`QueryExecutor.execute`), preserving `NULL`s and column names. However, **no column-count limit** (`max_columns`), **no SQL length/complexity limit**, and **no concurrency limit** exist.
11. **Result truncation reported:** Yes (`"truncated": len(fetched) > self.max_rows`).
12. **Temporary resources closed deterministically:** Yes (`cursor.close()` and `connection.close()` in `finally:`).
13. **Workspace database paths from trusted registry metadata:** **VULNERABLE TO CALLER-SUPPLIED PATH TRAVERSAL.** `DatasetRegistry.create_workspace(name, workspace_id)` builds `(self.workspaces_dir / f"{ws_id}.db").resolve()` without validating `workspace_id` against `..` / path separators, and neither `recover_workspace_state()` nor `QueryExecutor` verifies that resolved `database_path` resides within the configured storage root.
14. **User input influencing database paths:** An attacker calling `POST /workspaces` with a craftily formed `workspace_id` (e.g. `../../outside`) could create/open `.db` files outside `workspaces_dir`. `POST /query` resolves paths from `registry.db` only, so validating `workspace_id` and containment in storage root closes this vector completely.
15. **SQL functions accessing files or resources:** **VULNERABLE AT BOTH AST AND SQLITE LAYERS.** Neither `SQLValidator` nor `QueryExecutor._authorizer` blocks dangerous functions (`load_extension`, `readfile`, `writefile`, `fts3_tokenizer`, etc.) or disables `enable_load_extension(False)`.
16. **Recursive CTEs running indefinitely:** **VULNERABLE.** No `PRAGMA`, progress handler deadline, or CTE complexity bound limits runaway recursive CTEs.
17. **Oversized/complex queries exhausting CPU or memory:** **VULNERABLE.** No bounds exist on SQL string length, AST node count, JOIN count, subquery count, CTE count, nesting depth, `LIMIT` upper bound, selected column count, or concurrent SQL executions (`main.py` semaphore missing).

---

## 3. Additional Gaps Identified

- **Single-statement & AST safety (`SQLValidator`):** `is_read_only()` checks `isinstance(parsed, (exp.Select, exp.Union))`, which should also walk the entire AST to forbid hidden DML/DDL/COMMAND/PRAGMA/TRANSACTION/ATTACH/DETACH/TEMP nodes, explicitly forbid SQLite internal tables (`sqlite_master`, `sqlite_schema`, `sqlite_*`), disallow unregistered views, and enforce AST complexity caps.
- **SQL Parameterization (`Task H`):** Generated SQL literals (`WHERE` / `HAVING` comparisons, `IN`, `BETWEEN`, `LIKE`) are currently executed inline rather than bound via `?` parameters. AST-driven parameter extraction (preserving numeric/text/NULL types and skipping identifiers/aliases/constants) can bind predicate values safely via SQLGlot.
- **Structured Error Taxonomy & Leakage Prevention (`Task J`):** `POST /query` currently maps all execution failures to generic `"sql_execution_failure"` without `error_type` / `stage`, does not distinguish `execution_timeout` or `resource_limit_exceeded` or `unauthorized_table`, and `/upload` / `/upload-multiple` can echo raw exception strings containing filesystem paths.

---

## 4. Planned Phase 5 Defense-in-Depth Remediation

1. **Centralized Execution Security Config (`backend/sql/execution_config.py`):** Single source of truth for execution timeout (`10.0s` default), progress-handler step interval, max SQL length, max AST nodes, max nesting depth, max JOINs/CTEs/subqueries, max `LIMIT`, max output rows (`1000`), max returned columns (`100`), max concurrent DB executions (`4`), blocked functions, and read-only enforcement flags.
2. **Workspace & Path Hardening (`storage/registry.py`, `storage/paths.py`, `storage/schema_recovery.py`):** Strict `workspace_id` allowlist (`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`) + storage-root containment validation.
3. **AST Hardening (`sql/sql_validator.py`, `sql/sql_validation_gate.py`):** Deep AST read-only inspection (rejecting hidden DML/DDL/PRAGMA/TRANSACTION/ATTACH/DETACH/VACUUM/unregistered views/internal `sqlite_*` tables/blocked functions) + full complexity bounds (`length`, `ast_nodes`, `nesting_depth`, `joins`, `ctes`, `subqueries`, `limit`, `columns`).
4. **Hardened `QueryExecutor` (`database/query_executor.py`):** Trusted `ExecutionContext` validation (storage containment + allowed table allowlist), SQLite URI `mode=ro` (with clean non-file/missing error handling), `PRAGMA query_only=ON`, `enable_load_extension(False)`, strict allow/deny SQLite authorizer (table allowlist for `SQLITE_READ`, explicit `SQLITE_FUNCTION` blocking, view/internal table blocking, recursive CTE support within timeout), monotonic-deadline `set_progress_handler()`, `max_columns` + bounded `fetchmany(max_rows + 1)`, AST literal parameterization, semaphore concurrency guard, and deterministic cleanup in `finally:`.
5. **Structured Error Mapping (`main.py`):** Return sanitized `error_type`, `stage`, `message`, `request_id` without stack traces or raw filesystem paths while preserving existing response fields.
