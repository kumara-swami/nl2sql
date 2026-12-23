# Phase 9.1 — Backup & Restore End-to-End Validation Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Tool Tested:** `backend/scripts/backup_restore.py`  
**Environment:** Strictly disposable `tempfile.TemporaryDirectory()` — **production DB and existing backups untouched**

---

## 1. Test Workflow Executed

1. Created isolated backend runtime (`NL_TO_SQL_DATA_DIR` redirected to temporary dir) with `TestClient(main.app)` — `_lifespan` initialized an empty `0`-byte `nl_to_sql.db` alongside `registry.db`.
2. Registered user (`backupops@example.com`), created workspace `dr_test_ws` (`"DR Test Workspace"`).
3. Uploaded `dr_orders.csv` (`3` rows: `101 South 1250.5`, `102 North 3400.0`, `103 East 890.25`).
4. Created persistent conversation `"DR Recovery Thread"` and recorded a full turn (`2` messages, generated SQL, result metadata).
5. Executed `backup_restore.create_backup(data_dir, backup_root)` (online `sqlite3.Connection.backup()`, ZIP archive of `uploaded_datasets/`, redacted `config_snapshot.json`, SHA-256 `manifest.json`).
6. Executed `backup_restore.verify_backup(backup_dir)`.
7. Restored into a separate empty directory `restored_data/`.
8. Opened restored `registry.db`, `workspaces/dr_test_ws.db`, and restored CSV file independently and compared against originals.
9. Tested **corrupted backup handling** (1-byte bit-flip in DB backup AND 1-byte bit-flip in `uploaded_datasets.zip`) and **non-empty overwrite refusal**.

---

## 2. Actual Verified Results

| Check | Result | Evidence |
|---|---|---|
| Backup integrity check (`verify_backup`) | **PASS** | `backup_verify_ok: true` |
| Databases backed up | **PASS** | `["registry.db", "workspaces/dr_test_ws.db"]` |
| Zero-byte `nl_to_sql.db` handling | **PASS** | `skipped_zero_byte_nl_to_sql: true` (flagged as empty artifact, never treated as valid DB or restored) |
| Uploads archive created & verified | **PASS** | `uploads_archive_file_count: 1`, `zipfile.testzip() == None` |
| Workspace recovered | **PASS** | `workspace_recovered: true` (`dr_test_ws`, `"DR Test Workspace"`) |
| Dataset metadata recovered | **PASS** | `dataset_recovered: true` (`row_count == 3`) |
| Conversation & messages recovered | **PASS** | `conversation_recovered: true` (`2` messages, `"DR Recovery Thread"`) |
| SQLite table rows exact match | **PASS** | `[[101, "South", 1250.5], [102, "North", 3400.0], [103, "East", 890.25]]` == restored |
| Uploaded CSV SHA-256 exact match | **PASS** | `5bd269e61877ab026751e28e02f19e2fbb518fa3abb2c434f4edd75a2440fccf` == restored |
| Corrupted DB backup detected | **PASS** | `SHA-256 mismatch for workspaces/dr_test_ws.db` |
| Corrupted DB restore refused | **PASS** | `corrupted_db_restore_blocked: true` (`RuntimeError`) |
| Corrupted ZIP backup detected | **PASS** | `SHA-256 mismatch for uploads archive` |
| Non-empty target overwrite refused | **PASS** | `non_empty_overwrite_blocked: true` (`RuntimeError`) |
| Production DB & existing backups touched | **NO** | Strictly isolated temp directories |

---

## 3. Operational Caveat

Automated backup scheduling (cron/systemd) and external failure-alerting webhooks are **not** connected to live infrastructure yet. Operators must configure scheduled runs of `backend/scripts/backup_restore.py backup` and alert on exit code `!= 0`.
