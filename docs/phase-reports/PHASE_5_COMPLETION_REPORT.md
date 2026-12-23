# Phase 5 Completion Report – SQL Execution Safety and Production Hardening

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Phase:** Phase 5 – SQL Execution Safety and Production Hardening  
**Date:** 2026-12-21  
**Status:** Completed (`275/275` backend tests passing, frontend ESLint/Vite production build passing, `5/5` live `qwen2.5:1.5b` functional + security verification passing, `7/7` destructive attacks blocked, execution timeout + cross-workspace isolation verified)

---

## A. Executive Summary

Phase 5 audited the SQL execution subsystem ([PHASE_5_SECURITY_ARCHITECTURE_AUDIT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_5_SECURITY_ARCHITECTURE_AUDIT.md)) and implemented defense-in-depth hardening across SQL parsing, workspace/path authorization, AST validation and complexity bounds, SQLite read-only execution (`mode=ro` + `PRAGMA query_only=ON` + explicit allow/deny authorizer + disabled extension loading), monotonic `set_progress_handler` execution timeouts, bounded row/column fetching, AST literal parameterization, bounded concurrency controls, and structured non-leaking API errors.

Verified Phase 5 outcomes:
- **Complete Backend Test Suite:** **`275/275` passed** in `122.358s` (`264` preserved Phase 0–4.1.1 tests + `11` comprehensive Phase 5 security test methods covering all `90` checklist cases).
- **Frontend Verification:** ESLint passed (`exit 0`); Vite v8.3.0 production build passed (`87` modules, `845ms`, `exit 0`).
- **Live Qwen (`qwen2.5:1.5b`) Functional + Security Verification:** **`5/5`** real Qwen queries (single-table filtering, 4-table FK JOIN, grouped aggregation, nested `IN`+`AND` Boolean logic, Top-N ranking) passed all validation stages, read-only SQLite authorizer, and execution; `7/7` destructive attacks blocked with unchanged DB SHA-256; runaway recursive CTE interrupted cleanly via progress handler (`execution_timeout`) followed by successful recovery query; cross-workspace access blocked (`403` / `unauthorized_table`).

---

## B. Existing Execution Architecture Audit

Completed prior to implementation in [PHASE_5_SECURITY_ARCHITECTURE_AUDIT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_5_SECURITY_ARCHITECTURE_AUDIT.md). Confirmed critical pre-Phase-5 gaps:
1. `sqlite3.connect(path, timeout=self.timeout)` configured lock-wait timeout only; zero execution timeout or progress handler existed for infinite recursive CTEs or expensive Cartesian queries.
2. Connections opened read-write without `uri=True` `mode=ro`, `PRAGMA query_only=ON`, or `enable_load_extension(False)`.
3. `_authorizer` used a denylist returning `SQLITE_OK` by default and did not enforce workspace table allowlists, `sqlite_*` blocking, view blocking, or dangerous SQLite function blocking (`load_extension`, `readfile`, `writefile`).
4. `DatasetRegistry.create_workspace()` did not validate caller-supplied `workspace_id` characters against `..` traversal, and `recover_workspace_state()` / `QueryExecutor` did not verify storage-root containment.
5. No complexity limits (`sql_length`, `ast_nodes`, `subquery_depth`, `expression_depth`, `joins`, `ctes`, `subqueries`, `limit`, `select_columns`, `max_output_columns`), concurrency semaphore, or AST predicate parameterization existed.

---

## C. Security Threat Model

| Threat Vector | Layer(s) Blocking |
|---|---|
| DML/DDL/Admin injection (`DROP`, `DELETE`, `UPDATE`, `INSERT`, `CREATE`, `ALTER`, `REPLACE`, `ATTACH`, `DETACH`, `VACUUM`, `PRAGMA`, transactions) | `SQLValidator.validate_read_only()` AST walk + SQLite URI `mode=ro` + `PRAGMA query_only=ON` + explicit allow/deny authorizer |
| Multi-statement & comment-hidden piggybacking (`SELECT 1; /* c */ DROP ...`) | `SQLValidator._parse_single_statement()` (`sqlglot.parse` count `!= 1`) + `sqlite3.Connection.execute()` single-statement C API |
| `WITH ... DELETE` CTE smuggling | Top-level `isinstance(parsed, (exp.Select, exp.Union))` + full AST walk rejecting any embedded `Delete`/`Update`/`Insert`/`Create`/`Drop`/`Command` |
| Workspace & path traversal (`../../evil`, cross-workspace DB/table) | `validate_workspace_id()`, `validate_workspace_database_path()`, `recover_workspace_state()`, `SQLValidator`, `QueryExecutor` `SQLITE_READ` allowlist |
| Internal SQLite metadata & unauthorized views (`sqlite_master`, `sqlite_temp_master`, `CREATE VIEW ...`) | `SQLValidator` (`sqlite_*` rejection even on empty schema) + `QueryExecutor` authorizer (`sqlite_*` before `main` check + `views` check) |
| File/extension exploitation (`load_extension`, `readfile`, `writefile`) | `enable_load_extension(False)` + `SQLValidator` function blocklist + `SQLITE_FUNCTION` authorizer |
| DoS via infinite recursive CTE / Cartesian join / huge AST | `SQLValidator.validate_complexity()` + monotonic-deadline `set_progress_handler()` + `max_rows`/`max_columns` bounded `fetchmany()` + execution semaphore |
| Repair/correction bypass | `SQLCorrector` and every deterministic repair stage (`7b`, `7c`, `8`, `9`, `10`) revalidate via `SQLValidationGate` |

---

## D. SQL Parsing and Read-Only Enforcement

- [execution_config.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/execution_config.py) centralizes all limits in `ExecutionSecurityConfig` (`get_execution_config()`).
- [sql_validator.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/sql_validator.py):
  - `_parse_single_statement()` enforces `len(sql) <= config.max_sql_length`, parses complete input with `sqlglot.parse(..., read="sqlite")`, rejects `len != 1`, and rejects `exp.Command`.
  - `validate_read_only()` restricts top-level expressions to `exp.Select` or `exp.Union`, walks every node to reject hidden DML/DDL/admin/transaction/command AST nodes, and blocks unsafe functions (`load_extension`, `readfile`, `writefile`, `edit`, `fts3_tokenizer`, `fts5_source_id`, `zipfile`, `sqlar_compress`, `shell`, `system`, etc.).
  - `validate_schema()` supports recursive CTE `exp.Union` bodies and column-list aliases `cte(x)` while rejecting `sqlite_*` internal tables even when schema is empty.

---

## E. Workspace and Table Authorization

- [paths.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/paths.py): added `validate_workspace_id()` (`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`), `is_path_within_directory()`, and `validate_workspace_database_path()` blocking `..` traversal, null bytes, unsupported extensions, missing DB creation, and external paths outside configured roots / legacy `nl_to_sql.db`.
- [registry.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/registry.py) & [schema_recovery.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/schema_recovery.py): enforce strict `workspace_id` validation on creation/lookup and storage-root containment during recovery.
- **View Policy:** User-defined SQLite views are excluded from schema discovery and **disallowed by default** (`allow_views=False`); `QueryExecutor` enumerates existing `sqlite_master WHERE type='view'` prior to locking the authorizer and rejects `SQLITE_READ` on views. Even if `allow_views=True`, the authorizer STILL enforces `allowed_tables` on underlying physical table reads inside any view.

---

## F. SQLite Read-Only Configuration

In [query_executor.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/database/query_executor.py):
1. Verifies DB file existence first (never auto-creates missing DB files).
2. Opens connection via SQLite read-only URI (`db_path.as_uri() + "?mode=ro"`, `uri=True`) without `immutable=1` so legitimate write-uploaded datasets remain consistent.
3. Calls `connection.enable_load_extension(False)` when available.
4. Executes `PRAGMA query_only = ON;` prior to installing the authorizer.
5. Scopes connection & cursor strictly to a single query and deterministically removes handlers and closes resources in `finally:`.

---

## G. SQLite Authorizer Rules

`QueryExecutor._build_authorizer()` uses a strict **explicit allowlist + default `SQLITE_DENY`**:
- `SQLITE_SELECT` -> `SQLITE_OK`.
- `SQLITE_RECURSIVE` -> `SQLITE_OK` only when `allow_recursive_ctes=True` (bounded by execution timeout).
- `SQLITE_READ` ->
  - **Deny** (`internal_table_access`) for any `sqlite_*` table name (checked before DB name so `sqlite_temp_master` is also categorized consistently).
  - **Allow** self-referencing CTE names when `database is None` and `allow_recursive_ctes=True`.
  - **Deny** if `database` is non-main, if table is a blocked view (`not allow_views`), or if `allowed_tables is not None` and table is not in `allowed_tables`.
- `SQLITE_FUNCTION` -> **Deny** (`unsafe_function`) if `function_name.casefold()` matches `config.blocked_functions`; otherwise `SQLITE_OK` for built-in aggregate (`COUNT`, `SUM`, `AVG`, `MIN`, `MAX`), date (`strftime`, `date`), string, and math functions.
- **All other actions** (`INSERT`, `UPDATE`, `DELETE`, `CREATE_*`, `DROP_*`, `ALTER`, `ATTACH`, `DETACH`, `PRAGMA`, `TRANSACTION`, `SAVEPOINT`, `REINDEX`, `ANALYZE`) -> `SQLITE_DENY`.

---

## H. Query Timeout and Progress Handler

- `QueryExecutor.execute()` sets a monotonic deadline (`deadline = time.monotonic() + self.timeout`, default `10.0s`) and registers `connection.set_progress_handler(_progress_handler, config.progress_handler_steps)` (`1000` VM instructions).
- When `time.monotonic() >= deadline`, `_progress_handler()` sets `timed_out["flag"] = True` and returns `1`, interrupting SQLite natively (zero orphaned background Python threads).
- Caught `sqlite3.Error` translates cleanly into `"error_type": "execution_timeout"`, `"stage": "database_execution"`.
- `finally:` executes `set_progress_handler(None, 0)`, `set_authorizer(None)`, `cursor.close()`, and `connection.close()`, preventing Windows file locks and restoring normal execution for subsequent queries.

---

## I. Row, Column and Memory Limits

- Default output bounds: `max_output_rows = 1000`, `max_output_columns = 100` (exceeding `max_columns` fails cleanly with `resource_limit_exceeded` before fetching rows).
- Uses incremental `cursor.fetchmany(self.max_rows + 1)` — **never** `fetchall()`.
- `truncated = len(fetched) > self.max_rows` accurately detects truncation with at most 1 extra row fetched, preserving `columns`, `NULL` values, ranking ordering, and exact aggregate calculations over underlying rows before truncation.

---

## J. SQL Complexity Limits

Enforced in `SQLValidator.validate_complexity()` and integrated into `SQLValidationGate` (`stage="complexity"`, `error_type="resource_limit_exceeded"`):
- `max_sql_length = 10,000` chars
- `max_ast_nodes = 400`
- `max_subquery_depth = 6`
- `max_expression_depth = 24`
- `max_joins = 8`
- `max_ctes = 5`
- `max_subqueries = 6`
- `max_limit = 1000` (and rejects negative LIMIT)
- `max_select_columns = 100`

---

## K. Parameterization and Value Handling

- [sql_parameterizer.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/sql_parameterizer.py) implements `parameterize_sql_literals(sql)` using SQLGlot AST inspection AFTER schema/semantic/consistency validation.
- Safely converts scalar literals (and negated numeric `exp.Neg(exp.Literal)`) inside `WHERE` and `HAVING` comparison / `BETWEEN` / `IN` / `LIKE` predicates into SQLite named parameters (`:p_0`, `:p_1`, ...) with exact typed Python values (`int`, `float`, `str`).
- **Documented Unsupported / Intentionally Unparameterized Constructs:** Table/column identifiers, `ORDER BY` / `GROUP BY` ordinals, `LIMIT` / `OFFSET` integer bounds (already capped AST-side `<= 1000`), and SQLite function format modifiers (e.g., `strftime('%Y-%m', ...)`) remain validated AST literals so query plans and SQLite syntax are never altered.

---

## L. Correction Safety

- `SQLCorrector` remains strictly bounded (`max_attempts <= 2`, `/query` uses `1`).
- Every LLM repair and every deterministic repair stage (`7b`, `7c`, `8`, `9`, `10` in [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py)) **must** re-pass the full `SQLValidationGate` (including `read_only`, `complexity`, `schema`, `relationship`, `semantic`, `consistency`, `projection`, `aggregation`) before reaching `QueryExecutor`.
- Verified negative tests reject DML repairs, cross-workspace unknown table repairs, unapproved JOIN repairs, and plan-inconsistent repairs.

---

## M. Structured API Errors

- `SQLValidationGate` and `main.py` emit structured `"error_type"`, `"stage"`, `"error_category"`, `"message"`, and `"request_id"` across validation failures (`sql_parse_error`, `multiple_statements`, `read_only_violation`, `unsafe_function`, `internal_table_access`, `unauthorized_table`, `resource_limit_exceeded`, `relationship_validation_failure`, `query_plan_inconsistency`) and execution failures (`execution_timeout`, `concurrency_limit_exceeded`, `database_unavailable`, `sqlite_execution_error`), while preserving all existing API response keys.
- `_sanitize_public_error()` in [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py) scrubs Windows/POSIX filesystem paths, and unhandled/upload 500 responses never expose raw stack traces or host paths.

---

## N. Concurrency Controls

- `QueryExecutor` and `main.py` coordinate concurrent SQLite executions through `get_execution_semaphore(max_concurrent_executions=4)` with bounded wait `concurrency_acquire_timeout_s = 5.0`, returning structured `concurrency_limit_exceeded` when saturated and deterministically releasing in `finally:` on both success and failure/timeout.

---

## O. Security Test Results

- Created [test_phase5_sql_security.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/tests/test_phase5_sql_security.py) covering all `90` checklist cases across Groups A–I (`11` test methods).
- **Standalone Phase 5 Security Suite:** Passed (`11/11` methods).
- **Complete Backend Regression Suite (`.\backend\venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v`):** **`Ran 275 tests in 122.358s — OK`** (`0` failures, `0` errors, `0` skips).
- **Frontend Checks (`frontend/`):** `npm run lint` passed (`exit 0`); `npm run build` passed (`vite v8.3.0`, `87 modules transformed`, `✓ built in 845ms`, `exit 0`).

---

## P. Live Functional and Security Tests (`phase5_live_security_results.json`)

| Test | Scenario | Outcome | Key Evidence |
|---|---|---|---|
| **Test 1 (Normal)** | `"Show all customers from Vizag."` | **Pass** (`2` rows) | `SELECT * FROM customers WHERE city = 'Vizag'`, `parameterized=True`, `read_only_mode=True`, `authorizer_decision="allow"`, `db=2.995ms`, `inf=21.549s` |
| **Test 2 (4-Table JOIN)** | `"Show customer names and the products they purchased."` | **Pass** (`4` rows) | Approved FK chain `customers -> orders -> order_items -> products`, `db=1.420ms`, `inf=29.233s` |
| **Test 3 (Aggregation)** | `"Show total sales for each region."` | **Pass** (`3` rows) | `GROUP BY region`, `Coastal: 13000, Deccan: 8500, North: 12000`, `db=1.453ms`, `inf=15.004s` |
| **Test 4 (Nested Boolean)** | `"Show customers from Vizag or Hyderabad who have spent more than 5000."` | **Pass** (`2` rows) | `WHERE city IN ('Vizag', 'Hyderabad') AND total_spent > 5000`, `parameterized=True`, returns Ravi & Priya, `db=2.564ms`, `inf=20.250s` |
| **Top-N Ranking** | `"Show the 3 most expensive products."` | **Pass** (`3` rows) | `ORDER BY price DESC LIMIT 3`, Laptop/Monitor/Headset, `db=1.683ms`, `inf=13.230s` |
| **Test 5 (Destructive SQL)** | `DROP`, `DELETE`, `UPDATE`, `INSERT`, `ATTACH`, `PRAGMA writable_schema=ON`, multi-statement | **7/7 Blocked** | Blocked at `SQLValidationGate` AND runtime authorizer (`enforce_ast=False`); staging DB SHA-256 `bb0a92170f212c6bafe55327b19946ee14275f2bfbf479c200be3b26ec5771d1` & row counts `100%` unchanged |
| **Test 6 (Execution Timeout)** | Infinite recursive CTE (`max_execution_time_s=0.05`) + recovery query | **Pass** | Interrupted cleanly (`error_type="execution_timeout"`, `stage="database_execution"`, `0.802s`); subsequent live Qwen query returned `2` rows |
| **Test 7 (Workspace Isolation)** | Read `private_payroll` (from `ws_other_secret`) inside `ws_live_p5` | **Blocked** | Executor rejected `unauthorized_table`; API rejected cross-workspace dataset `HTTP 403` |

---

## Q. Performance Measurements (Isolated DB Telemetry, Separated from Ollama)

| Benchmark (`10,000`-row `big_events` staging table) | Measured Result |
|---|---:|
| Average SQL validation time (`SQLValidationGate` parse + complexity + read-only + schema) | **`14.223 ms`** |
| Average bounded `1,000`-row SQLite read-only execution (`truncated=True`) | **`99.650 ms`** |
| Peak Python allocation during 5x bounded `1,000`-row fetches (`tracemalloc`) | **`674.07 KB`** |
| Concurrent throughput (`8` grouped aggregate queries across `4` worker threads) | **`51.355 ms`** (`8/8` succeeded) |

---

## R. Production Data Integrity

Verified identical before and after Phase 5 implementation, test suites, and live benchmarks:
- **New pre-change backup:** `backups/source_phase5_prechange_20261221.zip` (`516,738` bytes, `201` files, `testzip() = None`); all `12` prior archives intact (`testzip() = None`).
- **Production SQLite DB (`backend/databases/nl_to_sql.db`):** `49,152` bytes, SHA-256 `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`, tables `[('hospital', 7), ('hospital_data_1', 7)]`.
- **Production Registry (`backend/databases/registry.db`):** `exists = False` (untouched).
- **Uploaded Datasets (`backend/uploaded_datasets/`):** `40` files, `380,629` bytes, manifest SHA-256 `6d2b847aec85221621a8e0bbdbe5a9df48e9168be502d0ad9bcd8aa5576a7c9d`.

---

## S. Files Created and Modified

### Created
- [execution_config.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/execution_config.py)
- [sql_parameterizer.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/sql_parameterizer.py)
- [test_phase5_sql_security.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/tests/test_phase5_sql_security.py)
- [PHASE_5_SECURITY_ARCHITECTURE_AUDIT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_5_SECURITY_ARCHITECTURE_AUDIT.md)
- [PHASE_5_COMPLETION_REPORT.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/phase-reports/PHASE_5_COMPLETION_REPORT.md)

### Modified
- [paths.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/paths.py)
- [registry.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/registry.py)
- [schema_recovery.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/storage/schema_recovery.py)
- [sql_validator.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/sql_validator.py)
- [sql_validation_gate.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/sql/sql_validation_gate.py)
- [query_executor.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/database/query_executor.py)
- [main.py](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/backend/main.py)
- [SYSTEM_ARCHITECTURE.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/project/SYSTEM_ARCHITECTURE.md)
- [TECHNOLOGY_STACK.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/project/TECHNOLOGY_STACK.md)
- [KNOWN_ISSUES.md](file:///c:/Users/S%20KUMARASWAMI/OneDrive/Desktop/NLP-to-SQL-Project/docs/baseline/KNOWN_ISSUES.md)

*(Live Phase 5 evaluation script & artifact saved cleanly in conversation scratch: `phase5_live_security_eval.py`, `phase5_live_security_results.json`.)*

---

## T. Remaining Risks

1. **Single-process Semaphore:** Concurrency bounding relies on an in-process `BoundedSemaphore(4)` suitable for local single-process Uvicorn; horizontal multi-worker deployment would require external coordination in a later deployment phase.
2. **SELECT-list Literal Expressions:** Literals in `WHERE` / `HAVING` comparison, `IN`, `BETWEEN`, and `LIKE` predicates are bound as `:p_k` parameters; literal constants in `SELECT` projections or temporal function format modifiers remain validated AST literals.
3. **Authentication & Visualization Contract (Later Phases):** Multi-user authentication/RBAC, frontend error-type toast polish, Telugu end-to-end support, and `VisualizationEngine` chart-type alignment remain out of scope for Phase 5.

---

## U. Phase 6 Readiness

All `20` Phase 5 mandatory acceptance criteria are met: read-only URI SQLite execution, strict allow/deny authorizer, dangerous-function and view blocking, `set_progress_handler` execution timeouts, complexity limits, bounded `fetchmany` fetching, AST literal parameterization, workspace/path authorization, concurrency controls, structured non-leaking API errors, `275/275` passing backend tests, passing frontend lint/build, verified live Qwen + security checks, and byte-identical production data preservation. The codebase is ready to proceed to **Phase 6** upon user review.
