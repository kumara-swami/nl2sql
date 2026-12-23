# Phase 2 Architecture Audit (Pre-Implementation Baseline)

This audit documents the actual dataset ingestion, database management, schema extraction, and state lifecycle observed in the codebase prior to Phase 2 changes.

## Findings Against the 14 Audit Questions

1. **How an uploaded file is currently stored:**
   - `backend/dataset/uploader.py:save_uploaded_file()` reads chunks (`1 MB`) synchronously from `UploadFile.file` and writes directly to `backend/uploaded_datasets/`. There is no file-size limit, content signature check, or rollback cleanup if downstream processing fails.
2. **How filenames are generated:**
   - `save_uploaded_file()` sanitizes via `Path(upload_file.filename).name` and appends an 8-character UUID hex (`<stem>_<uuid8><ext>`). Existing `backend/uploaded_datasets/` holds 40 accumulated files with no metadata linkage.
3. **How CSV and Excel files are read:**
   - `backend/dataset/processor.py:process_dataset()` uses `pd.read_csv(file_path)` (default UTF-8, `,` delimiter, no encoding fallback or malformed-row check) and `pd.read_excel(file_path)` (default sheet 0 only, no sheet-selection support).
4. **How missing values are handled:**
   - Missing values stay `NaN`/`None` (becoming SQL `NULL` on `to_sql`), and `isna().sum()` is reported in `information["missing_values"]`. No imputation or silent row deletion occurs, though completely empty files/rows in `/upload` are not rejected.
5. **How column names are converted into SQL column names:**
   - They are **not** converted or normalized at ingestion time: pandas writes raw header strings verbatim to SQLite (preserving trailing spaces like `"NAME "` and dots like `"H.NAME"`). Duplicate headers are silently mangled by pandas (`Col.1`) and blank headers become `Unnamed: 0`.
6. **How SQLite table names are generated:**
   - `/upload` hardcodes `table_name="dataset"` (`if_exists="replace"`).
   - `/upload-multiple` uses `database_manager.generate_table_name()` (lowercase `[^a-z0-9_]+` → `_`, `table_` prefix for leading digits, `_1`/`_2` suffix on collisions).
7. **Whether different uploads overwrite previous tables:**
   - **Yes:** `/upload` overwrites table `"dataset"` on every call (`if_exists="replace"`), leaving unrelated tables from prior `/upload-multiple` calls behind. `/upload-multiple` explicitly executes `DROP TABLE IF EXISTS` on **every** non-`sqlite_` table in `nl_to_sql.db` before importing!
8. **How the database engine is created and disposed:**
   - `database_manager.get_database_engine()` creates a short-lived `NullPool` SQLAlchemy engine (`sqlite:///databases/nl_to_sql.db`). Phase 1 added `dispose_engine()` in `finally` blocks across `main.py` and `database_manager.py`.
9. **How uploaded datasets are associated with database tables:**
   - **No persistent association exists.** No dataset ID, workspace ID, or metadata registry exists; the relationship between `uploaded_datasets/<file>` and SQLite table names is lost immediately after the HTTP response.
10. **How schema extraction identifies tables:**
    - `SchemaExtractor.extract()` calls `inspector.get_table_names()` across the entire `nl_to_sql.db` file (without filtering `sqlite_*` or soft-deleted/unregistered tables).
11. **How the application chooses the active dataset:**
    - There is no dataset selection. `/query` always queries whatever `current_database_path` and `current_schema` globals happen to hold in memory.
12. **How the current schema and database path are stored in memory:**
    - Stored in module-level globals in `backend/main.py`: `current_database_path`, `current_schema`, `current_schema_profile`, `pending_relationship_confirmations`, `confirmed_relationships`, and `conversation_manager`.
13. **Whether restarting FastAPI loses active dataset information:**
    - **Yes.** On startup `current_database_path` and `current_schema` initialize to `None`. Even though `backend/databases/nl_to_sql.db` contains `hospital` and `hospital_data_1` (7 rows each), `GET /schema` returns `404` and `POST /query` returns `400` until a user re-uploads.
14. **Whether multiple simultaneous requests can interfere with global state:**
    - **Yes.** Any `/upload` or `/upload-multiple` call globally mutates `current_database_path`, `current_schema`, and `nl_to_sql.db`, and clears `conversation_manager`, interfering with concurrent or separate logical workspaces.

## Target Phase 2 Improvements

- **Validation & Processing:** Configurable limits (`backend/dataset/config.py`), content/signature validation (`validator.py`), multi-encoding/delimiter CSV & sheet-aware Excel parsing (`processor.py`), deterministic duplicate/blank/keyword column normalization (`column_normalizer.py`), and transactional rollback on upload failure (`uploader.py`, `database_manager.py`).
- **Persistence & Isolation:** Dedicated SQLAlchemy metadata registry (`backend/databases/registry.db` via `backend/storage/registry.py`) tracking `workspaces` and `datasets`; `"default"` workspace preserving `backend/databases/nl_to_sql.db`; isolated per-workspace SQLite DBs under `backend/databases/workspaces/`; restart schema recovery (`backend/storage/schema_recovery.py`) verifying active registered tables against actual SQLite tables.
- **APIs & Frontend Compatibility:** Backward-compatible workspace/dataset lifecycle endpoints plus minimal updates in `frontend/src/` to support multi-table schema display, error messages, and workspace/dataset context.
