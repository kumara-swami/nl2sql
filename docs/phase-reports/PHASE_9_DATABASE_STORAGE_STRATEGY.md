# Phase 9 — Database, Persistent Storage, Backup & Recovery Strategy

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Phase Scope:** SQLite vs PostgreSQL Evaluation, Persistent File Storage, Zero-Byte DB Handling, Automated Backup & Recovery

---

## 1. Current Storage Architecture Assessment

| Store | Current Engine | Default Path | Data Held |
|---|---|---|---|
| Metadata, Auth, RBAC, Conversations | SQLite (`NullPool`) | `backend/databases/registry.db` | `workspaces`, `datasets`, `relationships`, `conversations`, `conversation_messages`, `conversation_states`, `users`, `workspace_members`, `auth_sessions`, `audit_events` |
| Legacy Default Workspace Data | SQLite (`NullPool`) | `backend/databases/nl_to_sql.db` | Legacy uploaded tables (absent on this clone) |
| Per-Workspace Uploaded Tables | SQLite (`NullPool`) | `backend/databases/workspaces/{ws_id}.db` | User-uploaded relational tables |
| Raw Uploaded Files | Local filesystem | `backend/uploaded_datasets/` | Original `.csv` / `.xlsx` / `.xls` files |

### Zero-Byte `backend/databases/nl_to_sql.db` Policy
- On a fresh clone without `nl_to_sql.db`, `_lifespan` → `ensure_default_workspace()` → `ensure_sqlite_database_file()` opens a SQLite connection with no DDL, creating an empty `0`-byte file.
- **Policy:** A `0`-byte `nl_to_sql.db` is strictly treated as an **empty artifact, never a valid production database**. `backend/scripts/backup_restore.py` records it under `skipped_empty_artifacts` and omits it from restored DBs.
- Production database SHA-256 reference from Phase 2.1 / 7.1 (`269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`, `49,152` bytes, `hospital` + `hospital_data_1`) remains absent on this clone (`backend/databases/` and `backups/` are gitignored).

---

## 2. SQLite vs Managed PostgreSQL Evaluation

| Dimension | Current SQLite (`NullPool`, single-instance) | Managed PostgreSQL + Object Storage |
|---|---|---|
| **Single-instance deployment** | Simple, zero extra DB infra, fast reads | Higher ops overhead for small single-node setups |
| **Multi-instance / horizontal scaling** | **UNSUITABLE** (file locks, split-brain across nodes) | **SUITABLE** (MVCC, shared network DB, multiple API replicas) |
| **Concurrent writes** | File-level write lock (risk of `database is locked`) | Row-level locking & high write concurrency |
| **Persistent volume requirement** | **Mandatory** (`NL_TO_SQL_DATA_DIR` on persistent disk) | Managed automated volume durability |
| **Schema migrations** | Ad-hoc `create_all()` + `ALTER TABLE` | Versioned Alembic migrations |
| **Backup & PITR** | Scheduled `sqlite3.Connection.backup()` snapshots | Automated continuous WAL archiving & PITR |
| **Per-workspace read-only sandboxing** | Strong (`mode=ro` + SQLite authorizer + progress handler) | Requires per-workspace schemas/roles + `statement_timeout` + `SET TRANSACTION READ ONLY` |
| **Uploaded files** | Local persistent disk volume | S3-compatible object storage (versioned, encrypted) |

### Recommendation (No Automatic Migration Performed)
1. **Short-term (Single-instance staging / pilot / capstone deployment):** Retain **SQLite** strictly on a **single Uvicorn worker** (`--workers 1`) backed by a **persistent volume** (`NL_TO_SQL_DATA_DIR=/data`) with scheduled verified backups (`backend/scripts/backup_restore.py`). Never run SQLite on ephemeral container storage.
2. **Long-term (Multi-user / multi-instance production):** Migrate **metadata/auth/sessions/conversations/audit** (`registry.db`) first to **Managed PostgreSQL** with **Alembic** migrations and move `uploaded_datasets/` to **S3-compatible object storage**. Keep analytical workspace query execution strictly isolated (either per-tenant PostgreSQL read-only roles/schemas with `statement_timeout`, or read-only DuckDB/SQLite snapshots downloaded from object storage).

### Migration Risks & Compatibility Implications
- **SQL Dialect:** Existing Phase 5 `SQLValidator` and `QueryExecutor` authorizer/progress-handler controls are SQLite-specific; switching analytical execution to PostgreSQL requires re-engineering read-only enforcement (`READ ONLY` transaction, restricted role, `statement_timeout`) and re-running the full Phase 5 & Phase 7.1 test suites.
- **Data Integrity:** Always capture and SHA-256-verify full SQLite backups before any future migration. Never overwrite existing databases in place.

---

## 3. Automated Backup & Recovery Procedure (`backend/scripts/backup_restore.py`)

### What Is Backed Up
1. **Databases:** Every non-empty `*.db` under `databases/` (`registry.db`, `nl_to_sql.db` if non-empty, `workspaces/*.db`) using Python's online **`sqlite3.Connection.backup()`** API (safe while live readers run).
2. **Uploaded Datasets:** Full ZIP archive (`uploaded_datasets.zip`) verified via `zipfile.testzip()`.
3. **Sanitized Configuration Snapshot:** `config_snapshot.json` containing non-secret configuration values and **key names only** for redacted secrets (`PASSWORD`, `SECRET`, `TOKEN`, `KEY`, `CREDENTIAL`) — zero secret values stored.
4. **Integrity Manifest:** `manifest.json` storing byte counts, SHA-256 checksums, `PRAGMA integrity_check` results, exact table row counts, and any skipped `0`-byte artifacts.

### CLI Commands
```bash
# Create, verify, and apply retention pruning (default: 30 days, keep minimum 7 backups)
python backend/scripts/backup_restore.py backup \
  --data-dir /data \
  --backup-root /backups \
  --retain-days 30 \
  --keep-count 7

# Independently verify backup checksums, ZIP integrity, and SQLite PRAGMA integrity_check
python backend/scripts/backup_restore.py verify \
  --backup-dir /backups/nl2sql_backup_YYYYMMDD_HHMMSS

# Restore safely into an isolated empty directory (refuses to overwrite non-empty targets)
python backend/scripts/backup_restore.py restore \
  --backup-dir /backups/nl2sql_backup_YYYYMMDD_HHMMSS \
  --target-dir /tmp/recovery_check
```

### Retention Policy & Failure Alerting
- **Proposed Retention:** Daily backups kept for `30` days (minimum `7` snapshots preserved regardless of age); weekly/monthly off-site encrypted snapshots kept `90`–`365` days.
- **Failure Handling:** Non-zero exit codes (`1` execution error, `2` checksum/integrity verification failure) so cron / systemd / CI alerts immediately notify operators via email/Slack/PagerDuty webhook (external alerting infrastructure not configured in this repo).

### Proposed Recovery Targets (Targets — NOT Verified SLAs)
- **Proposed RPO (Recovery Point Objective):** **24 hours** (daily scheduled snapshot) or **1 hour** (hourly cron for higher-activity deployments); **<5 minutes** once migrated to PostgreSQL WAL/PITR.
- **Proposed RTO (Recovery Time Objective):** **<30 minutes** for single-instance volume restore & health verification on typical datasets (<10 GB).

### Verification Status
Automated backup creation, `0`-byte `nl_to_sql.db` skipping, secret redaction in `config_snapshot.json`, SHA-256 manifest verification, isolated restoration, row-level equality, and overwrite-protection refusal are tested in `backend/tests/test_phase9_security_and_readiness.py` (`TestPhase9BackupAndRestore`).
