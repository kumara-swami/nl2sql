# Phase 2.2 Completion Report – Persistent Registry and Genuine Restart Verification

## A. Executive Summary

Phase 2.2 audited the persistent registry configuration, eliminated working-directory-dependent relative storage paths, enabled deterministic FastAPI startup initialization for `DatasetRegistry`, added environment-configurable staging storage (`NL_TO_SQL_DATA_DIR`, `NL_TO_SQL_DB_DIR`, `NL_TO_SQL_UPLOAD_DIR`), and verified persistence, workspace isolation, legacy hospital database compatibility, and live `qwen2.5:1.5b` querying across **genuine operating-system Uvicorn process restarts**.

Verified outcomes:
- **Backend Automated Tests:** `111/111` passed in `91.396s` (`0` failures, `0` errors), including `test_phase2_2_genuine_restart.py` (`5/5` pass) launching separate `uvicorn` OS subprocesses.
- **Frontend Checks:** `npm run lint` passed (exit `0`) and `npm run build` (`vite v8.3.0`) built `86` modules in `824ms` (exit `0`).
- **Genuine OS Restart + Live Qwen (`qwen2.5:1.5b`):** First Uvicorn process (`PID 17200`) uploaded and queried `students.csv`, shut down cleanly (`exited=True`), and a fresh second Uvicorn process (`PID 18108`) recovered workspaces, datasets, column mappings, profiles, schemas, cross-workspace isolation (`HTTP 403`), and executed a live Qwen query (`HTTP 200`, `5.374s`) without re-uploading.
- **Production Data Preserved:** `backend/databases/nl_to_sql.db` (`269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`, `hospital`: `7` rows, `hospital_data_1`: `7` rows) and `backend/uploaded_datasets/` (`40` files, `380,629` bytes) remain untouched.

---

## B. Actual Registry Database Location & Pre-Fix CWD Audit

### Audit Discovery (Task A)
Before Phase 2.2 changes:
- `backend/database/database_manager.py` defined `DATABASE_DIRECTORY = Path("databases")` (relative to process CWD).
- `backend/dataset/uploader.py` defined `UPLOAD_DIRECTORY = Path("uploaded_datasets")` (relative to process CWD).
- Consequently, launching from outside `backend/` (e.g., `c:\Users\S KUMARASWAMI\OneDrive\Desktop` during `test_phase1_regressions.py:test_health_endpoint_non_blocking_check`) previously wrote a `20,480`-byte `registry.db` and `0`-byte `nl_to_sql.db` under `C:\Users\S KUMARASWAMI\OneDrive\Desktop\databases\` instead of `backend/databases/`.
- Zero `registry.db` files existed inside `NLP-to-SQL-Project/`.

### Fixed Storage-Path Architecture (CWD-Independent & Configurable)

```text
Environment Overrides (optional)
  ├── NL_TO_SQL_DATA_DIR   ──► base root (defaults DB + upload subdirs)
  ├── NL_TO_SQL_DB_DIR     ──► overrides database + registry dir
  └── NL_TO_SQL_UPLOAD_DIR ──► overrides uploaded files dir
            │
            ▼ (default anchored to backend/storage/paths.py:BACKEND_ROOT)
Resolved Absolute Directories (CWD-independent)
  ├── DATABASE_DIRECTORY   ──► <root>/databases/
  │     ├── nl_to_sql.db          (legacy / default workspace SQLite DB)
  │     ├── registry.db           (DatasetRegistry persistent SQLAlchemy DB)
  │     └── workspaces/<ws_id>.db (isolated per-workspace SQLite DBs)
  └── UPLOAD_DIRECTORY     ──► <root>/uploaded_datasets/
```

When no override variables are set, the active application resolves:
- Registry path: `c:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project\backend\databases\registry.db`
- Default DB path: `c:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project\backend\databases\nl_to_sql.db`
- Upload directory: `c:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project\backend\uploaded_datasets`

---

## C. Registry Initialization Behavior

- Previously, `_lifespan` in `backend/main.py` yielded without calling `dataset_registry.ensure_default_workspace()`, so registry initialization only occurred lazily on the first endpoint access.
- **Phase 2.2 Correction:** `backend/main.py:_lifespan()` now calls `dataset_registry.ensure_default_workspace()` and `recover_workspace_state(dataset_registry, DatasetRegistry.DEFAULT_WORKSPACE_ID)` on ASGI startup before any HTTP request arrives.
- Verified behaviors:
  - Registry directories and `registry.db` (`workspaces` and `datasets` tables) are created automatically at application startup.
  - `NullPool` SQLAlchemy engines dispose deterministically after every operation (`_get_engine()` -> `try ... finally: engine.dispose()`).
  - Repeated calls to `ensure_default_workspace()` across multiple `DatasetRegistry()` instances are idempotent and do not duplicate workspace or bootstrapped dataset rows.
  - `GET /health` exposes `"registry_path"` for direct runtime verification.

---

## D. Storage Configuration Changes

Created `backend/storage/paths.py` and updated `backend/database/database_manager.py`, `backend/dataset/uploader.py`, and `backend/storage/registry.py`:
- `NL_TO_SQL_DATA_DIR`: redirects both `databases/` and `uploaded_datasets/` under an isolated directory.
- `NL_TO_SQL_DB_DIR`: overrides the database & registry directory independently.
- `NL_TO_SQL_UPLOAD_DIR`: overrides the uploaded dataset directory independently.
- All stored paths in `workspaces.database_path` and `datasets.stored_path` are `.resolve()`d to absolute paths so subsequent startups from any working directory remain consistent.
- Updated `backend/tests/test_phase1_regressions.py:test_health_endpoint_non_blocking_check` to isolate `database_manager.DATABASE_DIRECTORY` to a `TemporaryDirectory` so unit tests never touch production or parent-desktop directories.

---

## E. First Process Test Results (`PID 17200`)

Executed via genuine `subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "54001"])` launched from an alternate `cwd` (`.../alt_cwd`) with `NL_TO_SQL_DATA_DIR` pointing to an isolated staging directory:
- **Process ID / Port:** `PID 17200`, port `54001`.
- **Startup Registry Created:** `True` (`...\tmpykhklqqp\databases\registry.db` verified on `/health` before any mutations).
- **Workspaces Created:** `ws_students` (`...\workspaces\ws_students.db`), `ws_sales` (`...\workspaces\ws_sales.db`).
- **Uploaded CSV (`ws_students`):** `students.csv` (5 rows) -> `dataset_id: "ds_3493c85a36f5"`, `table_name: "dataset"`, `schema_tables: ["dataset"]`.
- **Uploaded CSV (`ws_sales`):** `orders.csv` (2 rows).
- **Live Query in Process 1 (`"Show all students from the CSE department."`):**
  - **HTTP Status:** `200`, `success: true`
  - **Generated SQL:** `SELECT name, marks, age FROM dataset WHERE department = 'CSE';`
  - **Returned Rows:** `[{"name": "Ravi", "marks": 85, "age": 20}, {"name": "Arjun", "marks": 78, "age": 22}]`

---

## F. Operating-System Process Shutdown Evidence

- First Uvicorn process `PID 17200` was terminated using Windows process-tree shutdown (`taskkill /F /T /PID 17200`) and waited via `proc.wait(timeout=15)`.
- Exit verification: `{"pid": 17200, "returncode": 1, "exited": true}` (`proc.poll()` non-None confirmed before launching Process 2).
- Second Uvicorn process launched as a completely separate OS process on a different port (`PID 18108`, port `61521`, `distinct_pid: true`).

---

## G. Second Process Recovery Results (`PID 18108`)

Launched against the same `NL_TO_SQL_DATA_DIR` staging directory with zero shared Python process state and zero re-uploads:
- **Registry Path Recovered:** `...\tmpykhklqqp\databases\registry.db`
- **Recovered Workspaces:** `["default", "ws_students", "ws_sales"]`
- **Recovered Dataset:** `dataset_id: "ds_3493c85a36f5"`, `table_name: "dataset"`, `column_mapping_count: 5`, `profile_present: true`
- **Recovered Schemas:** `ws_students` -> `["dataset"]`; `ws_sales` -> `["dataset"]`
- **Related-Table Coexistence (`TestPhase22GenuineProcessRestartTests`):** Across OS restart (`PID_1` -> `PID_2`), workspace `ws_rel` recovered `["customers", "purchases"]` together and preserved duplicate-normalized column mappings and SQLite row contents.

---

## H. Workspace Isolation Results Across Restarts

- `ws_students` (`...\workspaces\ws_students.db`) and `ws_sales` (`...\workspaces\ws_sales.db`) resolved to distinct physical SQLite files.
- Cross-workspace `GET /datasets/{ds_b}?workspace_id=ws_students` returned **`HTTP 403`**.
- Cross-workspace `GET /datasets/{ds_a}?workspace_id=ws_sales` returned **`HTTP 403`**.
- Automated `test_genuine_uvicorn_process_restart_and_workspace_isolation` additionally verified isolated schemas and bidirectional `403` enforcement for `ws_alpha` vs `ws_beta` after OS process restart.

---

## I. Legacy Default Database Compatibility (`PID 22000`)

Executed with an isolated copy of `backend/databases/nl_to_sql.db` placed into a staging `<staging>/databases/nl_to_sql.db` before starting a genuine Uvicorn OS process (`PID 22000`):
- **Startup Discovery:** `/health` reported `database_loaded: true`, `schema_loaded: true`.
- **Tables & Datasets:** `GET /schema` returned `["hospital", "hospital_data_1"]`; `GET /datasets` returned `2` bootstrapped `sqlite_legacy` entries (`hospital`: 7 rows, `hospital_data_1`: 7 rows).
- **Staged Copy Preservation:** SHA-256 of staged `nl_to_sql.db` remained identical before and after startup and querying (`staged_db_sha_unchanged: true`).
- **Live Query (`"Show all patients from Guntur in hospital table."`):**
  - **HTTP Status:** `200`, `success: true`
  - **Generated SQL:** `SELECT * FROM hospital WHERE CITY = 'GUNTUR';`
  - **Returned Rows:** `[{"NAME ": "RAMU", "AGE": 25, "CITY": "GUNTUR", "DISEASE": "MALARIA"}, {"NAME ": "SRIMUKHI", "AGE": 19, "CITY": "GUNTUR", "DISEASE": "FEVER"}]`

---

## J. Live Qwen Verification After Genuine Restart (`PID 18108`)

Executed on Process 2 (`PID 18108`) against the CSV uploaded by Process 1 (`PID 17200`) with question `"Show all students from the CSE department."` (real Ollama `qwen2.5:1.5b`, no `FakeLLM`):
- **HTTP Status:** `200`, `success: true`
- **Generated SQL:**
  ```sql
  SELECT name, age, marks, student_id
  FROM dataset
  WHERE department = 'CSE';
  ```
- **SQL Validation Gates:** `syntax: true`, `schema: true`, `semantic: true`, `read_only: true`, `projection: true`, `aggregation: true` (6/6 passed).
- **Returned Records:**
  - `{"name": "Ravi", "age": 20, "marks": 85, "student_id": 1}`
  - `{"name": "Arjun", "age": 22, "marks": 78, "student_id": 3}`
- **Ollama Inference Metrics:** `model: "qwen2.5:1.5b"`, `prompt_chars: 1758`, `prompt_eval_count: 444`, `eval_count: 25`, `load_duration_s: 0.014`, `prompt_eval_duration_s: 0.135`, `eval_duration_s: 3.134`, `total_duration_s: 3.311`, `elapsed_s: 5.374`.

---

## K. Automated Test Results

### Backend Suite
Command:
```powershell
c:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project\backend\venv\Scripts\python.exe -B -m unittest discover -s c:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project\backend\tests -v
```
Result: **`Ran 111 tests in 91.396s — OK`** (`111/111` passed, `0` failures, `0` errors):
- All `106` prior tests (`test_integrated_pipeline.py`, `test_phase1_regressions.py`, `test_phase1_1_prompt_and_inference.py`, `test_phase1_1_2_agg_and_proj.py`, `test_phase2_dataset_management.py`) passed.
- All `5` new tests in `test_phase2_2_genuine_restart.py` (absolute/CWD-independent defaults, `NL_TO_SQL_DATA_DIR` redirection, idempotent registry init, genuine dual-Uvicorn OS restart + workspace isolation, and genuine startup legacy `nl_to_sql.db` bootstrap) passed.

### Frontend Checks
- `npm run lint`: exited `0` (`eslint .`).
- `npm run build`: exited `0` (`vite v8.3.0`, `86` modules transformed in `824ms`).

---

## L. Modified and Created Files

| File | Action | Description |
|---|---|---|
| `backups/source_phase2_2_prechange_20261217.zip` | Created | Pre-change source backup (`175` files, `344,966` bytes, `testzip() -> None`) |
| `backend/storage/paths.py` | Created | CWD-independent `BACKEND_ROOT` defaults + `NL_TO_SQL_DATA_DIR` / `NL_TO_SQL_DB_DIR` / `NL_TO_SQL_UPLOAD_DIR` resolution |
| `backend/database/database_manager.py` | Modified | Default `DATABASE_DIRECTORY` / `DATABASE_PATH` via `storage.paths` + `refresh_storage_paths()` |
| `backend/dataset/uploader.py` | Modified | Default `UPLOAD_DIRECTORY` via `storage.paths` + `refresh_upload_directory()` + resolved stored paths |
| `backend/storage/registry.py` | Modified | Store resolved absolute paths for `registry_path`, `workspaces_dir`, and `workspaces.database_path` |
| `backend/main.py` | Modified | Call `dataset_registry.ensure_default_workspace()` & startup recovery in `_lifespan`; expose `registry_path` in `/health` |
| `backend/tests/test_phase1_regressions.py` | Modified | Isolate `test_health_endpoint_non_blocking_check` to `TemporaryDirectory` |
| `backend/tests/test_phase2_2_genuine_restart.py` | Created | 5 storage-path, idempotency, genuine Uvicorn restart, and legacy bootstrap tests |
| `docs/phase-reports/PHASE_2_2_COMPLETION_REPORT.md` | Created | Phase 2.2 completion report |

---

## M. Data Preservation Confirmation

Verified after all Phase 2.2 runs completed:
- `backend/databases/nl_to_sql.db`: SHA-256 `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89` (unchanged), tables `{"hospital": 7, "hospital_data_1": 7}` (unchanged).
- `backend/databases/registry.db`: `False` (production `backend/databases/` untouched by staging runs).
- `backend/uploaded_datasets/`: `40` files, `380,629` bytes (unchanged).
- Prior backups (`Phase 0`, `Phase 1`, `Phase 1.1`, `Phase 1.1.2`, `Phase 2`) untouched.

---

## N. Remaining Limitations

1. Pre-existing accidental artifact `C:\Users\S KUMARASWAMI\OneDrive\Desktop\databases\` (created during Phase 2's relative-path `test_health_endpoint_non_blocking_check` run before this Phase 2.2 fix) was left untouched in accordance with Phase 2.1/2.2 non-deletion rules; the root cause is now eliminated.
2. Conversation history (`ConversationManager`) and pending relationship confirmations remain in-memory per workspace across restarts (scoped for Phase 3+).
3. Multi-workspace UI controls, chart contract fixes (`VisualizationEngine`), and Telugu NLP enhancements remain scoped for future phases.

---

## O. Final Phase 3 Readiness Assessment

**Verdict: READY FOR PHASE 3.**

All Phase 2.2 acceptance criteria (`1` through `11`) are verified: the active registry location is CWD-independent and configurable, startup initialization creates `registry.db` deterministically, workspace/dataset/schema recovery survives genuine Uvicorn OS process shutdown and restart, cross-workspace isolation holds after restart, legacy `nl_to_sql.db` compatibility is preserved, a live `qwen2.5:1.5b` query succeeds after genuine restart (`HTTP 200`), `111/111` backend tests pass, frontend lint/build pass, and original project data remains intact.
