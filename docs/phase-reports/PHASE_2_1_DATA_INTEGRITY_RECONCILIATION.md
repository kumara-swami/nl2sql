# Phase 2.1 – Data Integrity and Backup Reconciliation

**Audit Date:** 2026-12-17
**Audit Scope:** Strictly read-only inspection of backups, uploaded datasets, SQLite databases, registry/recovery behavior (isolated copy only), workspace isolation, restart recovery implementation, and Phase 2 verification artifacts. No source code, database, uploaded dataset, or existing backup was modified.

---

## A. Backup Inventory and Integrity

All backup archives in `backups/` and the pre-existing `backend.zip` in the project root were inspected using Python `zipfile.ZipFile` (`testzip()`) and read-only SQLite `PRAGMA integrity_check`.

| Backup / Archive Path | Kind / Phase | Size (Bytes) | Created | Modified | Entry Count | SHA-256 | Integrity Verification |
|---|---|---:|---|---|---:|---|---|
| `backups/source_baseline_20261217.zip` | Source (Phase 0) | 240,191 | 2026-12-17 15:13:08 | 2026-12-17 15:13:18 | 147 | `3de4eb34303306bf49208cca4b2844cd1d97764a0307e6da6fb5b27a6915e6a0` | `testzip() -> None` (**PASS**) |
| `backups/source_phase1_prechange_20261217.zip` | Source (Phase 1) | 267,666 | 2026-12-17 15:17:53 | 2026-12-17 15:17:59 | 157 | `235e67226e27df1d45b5feb6a26cb50abcd4da873a4f6b24ae4ab9db0c64980c` | `testzip() -> None` (**PASS**) |
| `backups/source_phase1_1_prechange_20261217.zip` | Source (Phase 1.1) | 281,602 | 2026-12-17 18:41:00 | 2026-12-17 18:41:21 | 161 | `24a710932343f3080d4e60d155e0b6ae99f955553fb9c1d493e3c8e62dd3a182` | `testzip() -> None` (**PASS**) |
| `backups/source_phase1_1_2_prechange_20261217.zip` | Source (Phase 1.1.2) | 297,823 | 2026-12-17 18:51:41 | 2026-12-17 18:52:10 | 164 | `69520c0e47cd22f244962bf7e81bafc65f29acd0fc99455189c4bda8d06b8dba` | `testzip() -> None` (**PASS**) |
| `backups/source_phase2_prechange_20261217.zip` | Source (Phase 2) | 306,702 | 2026-12-17 19:00:29 | 2026-12-17 19:00:56 | 166 | `1af02d844b91fc125c34eabeea98cbc35f6199b367fcf41a3932f4fa1190a335` | `testzip() -> None` (**PASS**) |
| `backups/data_phase2_prechange_nl_to_sql_20261217.sqlite` | Database (Phase 2) | 49,152 | 2026-12-17 19:00:56 | 2026-12-17 19:00:56 | 2 tables | `34e0333095fb6e4adb21d0b5f1b8630a621e4d1e849f36778a1dd552759d97f4` | `PRAGMA integrity_check -> ['ok']` (**PASS**) |
| `backups/data_phase2_prechange_uploads_20261217.zip` | Uploads (Phase 2) | 255,346 | 2026-12-17 19:00:58 | 2026-12-17 19:00:58 | 40 | `4af6aa912ff17e89f55b9a121fb19fc033adb771791fffa18810c2703a87e9a9` | `testzip() -> None` (**PASS**) |
| `backend.zip` | Pre-existing root archive | 288,232,224 | 2026-12-12 09:41:09 | 2026-12-12 10:00:32 | 38,459 | `06bbfeb4cf9c463dfe2c1f2f59880bd536b3d3422d102046481d47accc8686af` | `testzip() -> None` (**PASS**) |

**Phase 2 Backup Separation Confirmed:** Source (`source_phase2_prechange_20261217.zip`), SQLite database (`data_phase2_prechange_nl_to_sql_20261217.sqlite`), and uploaded datasets (`data_phase2_prechange_uploads_20261217.zip`) are distinct, non-overlapping artifacts and all open cleanly with zero corrupt entries. None of the five `source_*.zip` archives contain `uploaded_datasets/` entries (`upload_entry_count = 0`).

---

## B. Uploaded-File Count Discrepancy Investigation (`41` vs `40`)

1. **Historical Claims Located in Docs:**
   - `docs/baseline/PROJECT_BASELINE.md:10` and `docs/baseline/PHASE_0_COMPLETION_REPORT.md:23,68` recorded `41 dataset files (Hospital.xlsx, student-data.csv, and 39 UUID-suffixed .xlsx files)`.
   - `docs/phase-reports/PHASE_1_COMPLETION_REPORT.md:116` and `docs/phase-reports/PHASE_1_1_2_COMPLETION_REPORT.md:113` repeated `41 files`.
   - `docs/phase-reports/PHASE_2_ARCHITECTURE_AUDIT.md:10` and `docs/phase-reports/PHASE_2_COMPLETION_REPORT.md:11,155` recorded `40` files totaling `380,629` bytes.

2. **Filesystem & Timestamp Inspection of `backend/uploaded_datasets/`:**
   - Recursive scan confirmed **exactly 40 files** (`0` subdirectories, `0` hidden files, `380,629` bytes total) — no extra `uploaded_datasets` directory exists anywhere else on disk.
   - All 40 files have modification timestamps strictly **between `2026-12-10 09:58:35` and `2026-12-17 11:45:45`**, predating Phase 0 (`2026-12-17 15:13:08`):
     - `student-data.csv` (1 file, `40,693` bytes, `mtime=2026-12-10 09:58:35`)
     - `Hospital.xlsx` (1 file, `8,709` bytes, `mtime=2026-12-10 10:03:43`)
     - **19 paired UUID-suffixed uploads** = **38** files (`19` x `Hospital_<uuid8>.xlsx` at `8,709` bytes each + `19` x `Hospital-Data-1_<uuid8>.xlsx` at `8,724` bytes each, created in pairs 1–38 seconds apart between `2026-12-11 11:18:24` and `2026-12-17 11:45:45`).
     - Total = `1 + 1 + 38 = 40` files. Every `Hospital_*` file has an intact `Hospital-Data-1_*` pair (zero unpaired halves).

3. **Comparison With `backend.zip` (Created `2026-12-12 10:00:32`):**
   - `backend.zip` contains 21 entries under `backend/uploaded_datasets/`: **1 directory entry** (`backend/uploaded_datasets/`) plus **20 files** (`Hospital.xlsx`, `student-data.csv`, and 9 pairs = 18 UUID-suffixed files). Notice how including the directory entry turns 20 files into `21`.

4. **Reconciliation Conclusion (Honest Assessment):**
   - **Zero files were lost, moved, or altered during Phase 2:** All `40` files in `backups/data_phase2_prechange_uploads_20261217.zip` (taken at `19:00:58` before Phase 2 edits) match `backend/uploaded_datasets/` 100% by filename, byte size, and SHA-256 hash.
   - **Historical `41` vs `40` before Phase 2:** No file-level manifest or data backup of `uploaded_datasets/` was captured in Phase 0, Phase 1, Phase 1.1, or Phase 1.1.2. Therefore, **an exact historical file-by-file comparison back to Phase 0's `41` claim cannot be definitively established**. Two explanations remain possible: (a) a Phase 0 off-by-one counting error (e.g., counting the directory entry/header line alongside 40 files, mirroring how `backend.zip` lists 21 entries for 20 files, then deriving `41 - 2 = 39` UUID files), or (b) one file removed before Phase 2 pre-change backup (`19:00:58`). The symmetric `19`-pair (`38`-file) history makes (a) plausible, but because no Phase 0 upload manifest exists, the pre-Phase-2 `41` vs `40` discrepancy cannot be completely proven resolved.

---

## C. File-Level Comparison (`backups/data_phase2_prechange_uploads_20261217.zip` vs `backend/uploaded_datasets/`)

All 40 files match **100% byte-for-byte**. (Total: `380,629` bytes; `40/40 MATCH`; `0 ONLY_IN_BACKUP`; `0 ONLY_ON_DISK`; `0 MISMATCH`.)

| File | Previous backup | Current directory | SHA-256 comparison | Status |
|---|---|---|---|---|
| `Hospital-Data-1_05907e40.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_065942f1.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_0d3e6277.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_189836b6.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_1d842672.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_314dc5fb.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_387a8bf6.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_5625b674.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_6afcc631.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_787185e7.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_8202036d.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_85dd5e15.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_93eef2a9.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_9c146243.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_b7e2c37a.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_cfbd38f1.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_df6f2ea9.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_e0f3d95f.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital-Data-1_c7d053a0.xlsx` | 8,724 B | 8,724 B | `072678342836a679c6519a001a330559f86bb1be864c6b8432a265aa339afa9d` == `07267834...` | MATCH |
| `Hospital.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_0444a5cf.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_0a215fc3.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_14696230.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_1c4280dc.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_1da9ae0b.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_2bddd8c4.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_2c47672e.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_45da0939.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_49b7d190.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_49efdbb6.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_4f1f8f67.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_50845008.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_5e5a89df.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_6c76af93.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_8b52c4dc.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_b45ba5e8.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_df89c17f.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_e6113e8d.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `Hospital_f49deaf1.xlsx` | 8,709 B | 8,709 B | `33def4c26e74f4813622823c99ae95c30e57908caad293491953403ad0e7a30c` == `33def4c2...` | MATCH |
| `student-data.csv` | 40,693 B | 40,693 B | `090381ecc266be66f7ee7044d8e26f0e14a3417a1e77afba78aba7cf2b2e813d` == `090381ec...` | MATCH |

---

## D. Original SQLite Database Integrity (`backend/databases/nl_to_sql.db`)

Inspected using read-only URI (`?mode=ro`):
- **File Size:** `49,152` bytes
- **Modified Timestamp:** `2026-12-17 11:45:45` (untouched before Phase 0–2)
- **File SHA-256:** `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`
- **`PRAGMA integrity_check`:** `ok`
- **Tables & Schema:**
  1. `hospital` (**7 rows**): columns `["NAME " (TEXT), "AGE" (BIGINT), "CITY" (TEXT), "DISEASE" (TEXT)]`, rows SHA-256: `6248b21726d59c10d0da90436d497c544133ff8c394a0a74477dcdf555b59e0a`.
  2. `hospital_data_1` (**7 rows**): columns `["NAME " (TEXT), "DISEASE" (TEXT), "H.NAME" (TEXT), "WARD NO" (BIGINT)]`, rows SHA-256: `df5fffcd05e9821e59a6be91c072776f4fdd7033c474d410539dcbca9abc7f98`.
- **Unexpected missing tables:** None.

---

## E. Database Backup Integrity (`backups/data_phase2_prechange_nl_to_sql_20261217.sqlite`)

Copied into an isolated temporary file and inspected via `?mode=ro`:
- **File Size:** `49,152` bytes
- **File SHA-256:** `34e0333095fb6e4adb21d0b5f1b8630a621e4d1e849f36778a1dd552759d97f4`
- **`PRAGMA integrity_check`:** `ok`
- **Tables, Columns & Row Hashes:** Identical to live `nl_to_sql.db` (`hospital`: 7 rows, `rows_sha256=6248b2...`; `hospital_data_1`: 7 rows, `rows_sha256=df5fff...`).
- **Why raw file SHA-256 differs (`DB_BYTE_IDENTICAL: False`):** Byte-level diff shows **only 6 header bytes out of 49,152 differ** (`[(26, '0x1', '0x0'), (27, '0xab', '0x1'), (42, '0x1', '0x0'), (43, '0x1c', '0x1'), (94, '0x1', '0x0'), (95, '0xab', '0x1')]`), corresponding exclusively to SQLite's 100-byte header counters written fresh by `sqlite3.Connection.backup()` (File Change Counter bytes 24–27, Schema Cookie bytes 40–43, Version-Valid-For bytes 92–95). All 49,146 remaining bytes (DDL and all row data) are byte-for-byte identical.

---

## F. Workspace Registry Consistency

- **On-disk state in `backend/databases/`:** Currently contains **only `nl_to_sql.db`** (`registry.db` and `workspaces/` do not yet exist in production because Phase 2 tests and live verification ran in isolated `TemporaryDirectory()` sandboxes to keep production files untouched).
- **Isolated bootstrap verification on a copy of real `nl_to_sql.db`:** Running `recover_workspace_state(DatasetRegistry(), "default")` against a temporary copy of `nl_to_sql.db`:
  - Preserved copy SHA-256 unchanged (`269b1a07... == 269b1a07...`).
  - Auto-bootstrapped `default` workspace pointing to the copy DB and registered both legacy tables (`hospital`: 7 rows, 4 cols, `sqlite_legacy`, `active`; `hospital_data_1`: 7 rows, 4 cols, `sqlite_legacy`, `active`).
  - Reported `consistency_ok: true`, `missing_tables: []`, `unregistered_tables: []`.
- **Automated Registry & Lifecycle Verification (`test_phase2_dataset_management.py`, isolated `TemporaryDirectory`):**
  - `workspaces` / `datasets` FK linkage verified; duplicate IDs rejected (`WorkspaceAlreadyExists` / `ValueError`); soft-delete preserves physical SQLite tables while excluding them from `list_datasets(..., include_deleted=False)` and `recover_workspace_state()`; restore checks physical DB & table existence (`WorkspaceRecoveryError` if missing); dropped physical table or deleted DB file is reported cleanly (`missing_tables` / HTTP `409`).

---

## G. Workspace Isolation Evidence

Verified through both read-only source inspection (`backend/main.py`, `backend/storage/registry.py`, `backend/storage/schema_recovery.py`, `backend/database/schema_extractor.py`) and isolated non-destructive execution:
- Each created workspace receives its own SQLite path (`<registry_dir>/workspaces/<workspace_id>.db`), while `default` resolves to `nl_to_sql.db`. `distinct_workspace_db_paths: true` verified.
- `get_dataset(dataset_id, workspace_id=...)` raises `CrossWorkspaceAccessError` (`HTTP 403`) on cross-workspace access (verified on both `GET /datasets/{id}?workspace_id=audit_w2` -> `403` and `POST /query` with `workspace_id="ws_b"` and `dataset_id` from `ws_a` -> `403`).
- An empty workspace `audit_w2` returns `HTTP 404` on `GET /schema?workspace_id=audit_w2` even while `audit_w1` and `default` contain tables.
- `SchemaExtractor.extract(allowed_tables=...)` and `SchemaAnalyzer.analyze(allowed_tables=...)` restrict inspected tables to active registered tables in the target workspace only.

---

## H. Restart Recovery Verification

Audit of `backend/tests/test_phase2_dataset_management.py` (`Phase2RestartRecoveryTests`, lines 590–680) and `phase2_live_verify.py`:
- **Honest Classification:** Phase 2 verified **simulated in-process restart recovery**, **NOT** a genuine OS process restart (`uvicorn` subprocess stop/start).
- `_simulate_backend_restart()` resets `main.active_workspace_id = "default"`, sets `main.current_database_path = None`, `main.current_schema = None`, `main.current_schema_profile = None`, clears `pending_relationship_confirmations` and `confirmed_relationships`, and reinstantiates `main.dataset_registry = DatasetRegistry()`.
- Upon subsequent requests (`/workspaces`, `/datasets`, `/schema`, `/query`), the backend reads persistent metadata exclusively from SQLite (`registry.db`), opens the recovered workspace SQLite DB, re-extracts schema cleanly, keeps soft-deleted datasets excluded, detects missing physical DB/tables (`HTTP 409`), and executes queries (including live `qwen2.5:1.5b` in `Test 6`).
- Because SQLite files (`registry.db` + `.db`) live on disk rather than module state, cross-process durability is structurally grounded, though an actual OS subprocess restart test (`uvicorn` kill + restart) has not yet been executed.

---

## I. Phase 2 Test Verification

Review of saved execution logs (distinguishing earlier failed runs from final passing runs):

| Run / Artifact | Scope | Outcome | Details |
|---|---|---|---|
| `steps/425/output.txt` (earlier failed attempt) | Full backend `unittest` (`106` tests) | **FAIL** (`failures=4, errors=11`, `22.151s`) | Caught `_DeterministicFakeLLM.generate_sql` omission, `/upload` / `/datasets` response keys, unclosed `sqlite3.connect`, and `active_tables` check before cross-workspace `dataset_id` validation in `/query`. |
| `steps/453/output.txt` (earlier failed attempt) | Full backend `unittest` (`106` tests) | **FAIL** (`failures=1`, `27.417s`) | `test_29` called `SQLValidator.validate()` (syntax-only) instead of `SQLValidationGate.validate()` (syntax + schema). |
| `steps/470/output.txt` (earlier failed verification script) | Isolated live script | **FAIL** (exit `1`, `40s`) | Script crash (`AttributeError: 'bool' object has no attribute 'get'`) in print helper after live Qwen `/query` had already returned `HTTP 200` (`26.882s`). |
| **`steps/461/output.txt` (final backend suite)** | All 106 backend tests (`unittest discover`) | **PASS** (`106/106`, `0` fail, `0` errors, `25.127s`) | All 62 Phase 0/1/1.1/1.1.2 tests + 44 Phase 2 tests pass (`_DeterministicFakeLLM` used for mocked `/query` tests). |
| **`steps/391/output.txt` (final frontend checks)** | `npm run lint` + `npm run build` | **PASS** (exit `0`) | ESLint passed (`0` errors); Vite `8.3.0` built `86` modules in `992ms`. |
| **`steps/476/output.txt` (final live & integration script)** | Tests 1–6 + Preservation check | **PASS** (exit `0`, `22s`) | CSV/XLSX/XLS/multi-table/isolation/simulated restart + Live `qwen2.5:1.5b` (`HTTP 200`, `4.576s`, `SELECT name, age, marks, student_id FROM dataset WHERE department = 'CSE';`, all 6 validation gates `true`, returned `[Ravi, Arjun]`). |

---

## J. Confirmed Inconsistencies

1. **Historical `41` vs `40` Upload Count Discrepancy (Pre-Phase 2):** Docs from Phases 0, 1, and 1.1.2 cite `41` files (`39` UUID `.xlsx` + `2`), whereas `backend/uploaded_datasets/` and `backups/data_phase2_prechange_uploads_20261217.zip` contain `40` files (`19` pairs = `38` UUID `.xlsx` + `2`). No loss occurred during Phase 2 (`40/40` verified by SHA-256).
2. **`nl_to_sql.db` vs Pre-Phase 2 SQLite Backup Raw SHA-256:** Differ by 6 SQLite header counter bytes (`sqlite3.Connection.backup()` normalizes change-counter/schema-cookie headers); schema and row contents are 100% identical.
3. **Production `registry.db` Not Yet Materialized:** Production `backend/databases/` contains only `nl_to_sql.db`; `registry.db` initializes lazily on first backend startup/request against the production directory.

---

## K. Any Remaining Uncertainty

1. **Pre-Phase 2 Origin of `"41"` File Count:** Because no file-level manifest or backup of `backend/uploaded_datasets/` was saved before `2026-12-17 19:00:58`, it cannot be proven with certainty whether Phase 0 counted a directory entry/off-by-one line or whether 1 file existed in `uploaded_datasets/` at `15:13` and was removed before `19:00:58` (when Phase 2 pre-change backups were taken).
2. **True OS Process Restart (`uvicorn` subprocess):** Restart recovery was validated through simulated in-process state clearing rather than killing and relaunching a live ASGI server subprocess.

---

## L. Final Data-Integrity Assessment

- **During Phase 2:** **100% Data Integrity Verified.** `backend/databases/nl_to_sql.db` (`hospital`: 7 rows, `hospital_data_1`: 7 rows), all 40 files in `backend/uploaded_datasets/` (`380,629` bytes), `backend.zip`, and all Phase 0–2 backup archives are intact, uncorrupted, and bit-verified.
- **Overall Phase 2 Acceptance Caution:** While **zero data loss occurred during Phase 2** (`40/40` pre-Phase-2 upload files and `2/2` SQLite tables verified intact), the **historical `41` vs `40` file count discrepancy from Phase 0 remains unverified at the individual filename level** due to the absence of a Phase 0 upload manifest. Accordingly, Phase 2 data preservation is **CONFIRMED**, while full historical reconciliation back to Phase 0 is **PARTIAL (unexplained pre-Phase-2 `41` vs `40` baseline count)** until/unless the author confirms the Phase 0 counting method or identifies any pre-Phase-2 removal.
