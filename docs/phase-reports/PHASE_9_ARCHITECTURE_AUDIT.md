# Phase 9 — Production Architecture Audit

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Audit Date:** 2026-12-23  
**Git Baseline:** `cd2e092` (pre-change backup: `backups/phase9_prechange_20261223_135721.zip`, 125 files, SHA-256 baseline: `backups/phase9_baseline_hashes_20261223_135721.txt`)  
**Phase 8.2 Prerequisite Status:** **BLOCKED / PENDING** (Ollama & `qwen2.5:1.5b` unavailable on this host; live-model verification remains pending)

---

## 1. Executive Summary

Prior to Phase 9, the application is a **single-user, local-only research prototype** with strong read-only SQL execution defenses (Phase 5) and a modular React 19 UI (Phase 8/8.1), **not** a production-ready multi-user service. This audit records concrete findings across authentication, authorization, workspace isolation, API security, secret/configuration management, storage durability, observability, model serving, and deployment.

**Overall Pre-Change Risk Rating:** **CRITICAL** for any network-exposed or multi-user deployment.

---

## 2. Architecture & Component Inspection

### 2.1 Frontend (`frontend/`)
- **Stack:** React `19.2.8`, Vite `8.3.0`, JavaScript, Axios `1.22.0`, Chart.js `4.5.1`, `react-chartjs-2` `5.3.1`, hash-based router (`#/` to `#/settings`), lazy-loaded routes (`App.jsx`).
- **API Client (`frontend/src/services/api.js`):** Centralizes 26 backend routes, normalizes Axios errors, supports `AbortController`, reads `VITE_API_BASE_URL` with fallback `http://127.0.0.1:8000`.
- **State (`frontend/src/context/AppContext.jsx`):** Stores `nl2sql.preferred_language` and `nl2sql.active_workspace_id` in `localStorage`. Holds workspaces, datasets, schema, relationships, and conversations in memory.
- **Gaps:**
  - No login/registration/logout screens or protected route guards.
  - No access/refresh token attachment, 401 refresh/reauthentication flow, or user-switch cache reset.
  - Fallback `http://127.0.0.1:8000` is baked into client source if `VITE_API_BASE_URL` is omitted at build time.
  - `node_modules` and `dist` are absent on this fresh clone.

### 2.2 Backend (`backend/`)
- **Stack:** Python `3.13`, FastAPI `0.141.1`, Uvicorn `0.52.4`, Pydantic `2.13.5`, SQLAlchemy `2.0.52`, SQLite, Pandas `3.0.5`, SQLGlot `30.18.0`, Requests `2.34.2`.
- **Endpoints (`backend/main.py`):** 26 HTTP routes across health/root (`2`), workspaces (`4`), relationships (`3`), conversations (`7`), uploads (`2`), datasets (`6`), schema (`1`), and natural-language query (`1`).
- **Global Mutable State (`backend/main.py:166-180`):**
  - `active_workspace_id`, `current_database_path`, `current_schema`, `current_schema_profile`, `pending_relationship_confirmations`, `confirmed_relationships`, and `conversation_managers` are process-global dictionaries/variables.
  - **Risk:** In a multi-user or multi-worker server, User A selecting workspace X mutates `active_workspace_id` for User B; in-memory relationship dicts diverge across workers.

### 2.3 Database & Persistent Storage
- **Metadata (`backend/storage/registry.py`):** SQLite `registry.db` with tables `workspaces`, `datasets`, `relationships`, `conversations`, `conversation_messages`, `conversation_state` (via SQLAlchemy `NullPool`).
- **Workspace Data:** Per-workspace SQLite database files plus legacy `backend/databases/nl_to_sql.db`.
- **Uploaded Files (`backend/dataset/uploader.py`):** Stored under `backend/uploaded_datasets/` (or `NL_TO_SQL_UPLOAD_DIR`).
- **Zero-byte `nl_to_sql.db` quirk:** On startup when `nl_to_sql.db` does not exist, `ensure_default_workspace()` calls `ensure_sqlite_database_file()`, which opens/closes SQLAlchemy with no DDL and creates an empty `0`-byte file. This artifact must never be treated as a valid production DB.
- **Multi-Instance Suitability:** **NOT suitable.** SQLite uses file-level write locking; concurrent multi-user writes risk `database is locked` errors, and local files are lost on ephemeral containers or split-brain across multiple instances.
- **Migrations:** No Alembic/versioned schema migration framework exists; schema evolution relies on `create_all()` + ad-hoc table helpers.

### 2.4 SQL Security (Accepted Phase 5 Controls — Must Preserve)
- `backend/sql/sql_validation_gate.py`, `sql_validator.py`, `sql_parameterizer.py`, `execution_config.py`, and `backend/database/query_executor.py` enforce:
  - Read-only SQLite URI (`mode=ro`)
  - Extension loading disabled + `PRAGMA query_only = ON`
  - Allowlist authorizer (`SQLITE_SELECT`, `SQLITE_READ`, allowed tables, blocked functions, blocked `sqlite_*` and non-`main` DBs)
  - Monotonic `set_progress_handler` execution timeout (`NL_TO_SQL_EXEC_TIMEOUT_S`, default `10s`)
  - Process-wide `BoundedSemaphore` concurrency cap (`NL_TO_SQL_MAX_CONCURRENT_EXECS`, default `4`)
  - AST node/depth/join/CTE/subquery/length limits + `fetchmany` row/column caps (`1000` / `100`)
  - Literal parameterization via SQLGlot AST
- **Status:** Strong defense-in-depth — **preserve verbatim without weakening**.

### 2.5 Ollama / Qwen Integration (`backend/llm/qwen_client.py`)
- Hardcoded default instantiation `qwen_client = QwenClient()` at `backend/main.py:172` (`model_name="qwen2.5:1.5b"`, `base_url="http://localhost:11434"`, `timeout=120`, `num_ctx=4096`, `keep_alive="15m"`).
- No environment variable wiring (`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_TIMEOUT_S`, `OLLAMA_NUM_CTX`, `OLLAMA_KEEP_ALIVE`) in `main.py`!
- **Current host status:** Ollama is **not installed or running**; port `11434` closed (**Phase 8.2 BLOCKED**).
- No outbound auth header support if Ollama is placed behind a secured reverse proxy/gateway.

### 2.6 File Upload Handling (`backend/dataset/uploader.py` & `validator.py`)
- **Strengths:** Streaming chunked write enforcing `25 MB` cap, 0-byte rejection, extension allowlist (`.csv`, `.xlsx`, `.xls`), binary/magic-byte checks, CSV decoding/jagged-row checks, Excel checks, cleanup on error.
- **Defects Identified:**
  1. `stem = Path(safe_filename).stem` in `backend/dataset/uploader.py:54` is **not sanitized** against control characters, reserved Windows names, excessive length, or weird Unicode/dot sequences.
  2. **No explicit containment check** (`is_path_within_directory(file_path, UPLOAD_DIRECTORY)`) before writing the file.
  3. **No global HTTP request body size cap middleware** ahead of multipart/JSON parsing.

### 2.7 Authentication & Authorization
- **Current State:** **NONE.** Every endpoint (including `/workspaces`, `/upload`, `/datasets/{id}`, `DELETE`, `/relationships`, `/conversations`, `/query`) accepts unauthenticated requests.
- **Cross-workspace/cross-user isolation:** `DatasetRegistry` validates dataset-to-workspace ownership when `workspace_id` is passed, **but** any caller can pass any `workspace_id` or omit it to inspect/modify any workspace.

### 2.8 API Security, CORS, Headers, Rate Limiting & Error Handling
- **CORS (`backend/main.py:152-160`):** Hardcoded `http://localhost:5173` and `http://127.0.0.1:5173`, `allow_methods=["*"]`, `allow_headers=["*"]`, `allow_credentials=True`.
- **Security Headers:** **Missing** (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Content-Security-Policy`, `Strict-Transport-Security`, `Cache-Control: no-store` on API/auth).
- **Rate Limiting:** **Missing** across all endpoints (brute-force login, upload flooding, LLM/SQL DoS risk).
- **Request ID & Structured Logging:** **Missing** request-ID propagation (`X-Request-ID`) and structured JSON logs capturing status, latency, auth/authz failures, upload/query errors, and Ollama latency.
- **Global Exception Sanitization:** `_sanitize_public_error()` exists for some paths, but there is **no global unhandled exception handler** guaranteeing unexpected exceptions never leak stack traces or internal paths; several `HTTPException(detail=str(error))` calls forward raw exception strings directly.
- **Health Checks:** Only `/health` exists (which triggers a synchronous 3s Ollama TCP check on every call); no separate fast `/health/live` liveness probe and `/health/ready` readiness probe distinguishing total backend failure from degraded LLM availability.
- **OpenAPI docs in production:** `/docs`, `/redoc`, `/openapi.json` remain exposed unconditionally even in production mode.

### 2.9 Secrets, Environment & Deployment Configurations
- No centralized `config.py` / startup environment validator.
- No root `.env.example` or environment-specific templates (dev / staging / production).
- No `Dockerfile`, `.dockerignore`, `docker-compose.yml`, reverse proxy config, or automated backup/recovery scripts exist in the repository.
- `.gitignore` properly ignores `.env`, `.env.*`, `*.pem`, `*.key`, `backend/databases/*.db*`, `backend/uploaded_datasets/`, and `backups/`.

---

## 3. Risk Register

| ID | Risk | Severity | Area | Phase 9 Remediation |
|---|---|---|---|---|
| R-01 | Zero authentication on all 26 API routes | **CRITICAL** | Auth | Implement user registration/login/logout/refresh + DB-backed hashed opaque tokens + `scrypt` password hashing |
| R-02 | Zero RBAC or user-to-workspace ownership enforcement | **CRITICAL** | Authz | Implement `users`, `workspace_members`, `sessions`, and `audit_events` tables; enforce Admin/Owner/Member on every route |
| R-03 | Global mutable `active_workspace_id` / cache leaks across concurrent users | **HIGH** | Isolation | Resolve workspace explicitly from authenticated request; stop relying on global `active_workspace_id` for authorization |
| R-04 | Unsanitized upload filename stem & missing root containment check | **HIGH** | Upload | Sanitize stem to safe ASCII `[A-Za-z0-9_-]`, cap length, verify `is_path_within_directory()` |
| R-05 | Hardcoded CORS + wildcard methods/headers + missing security headers | **HIGH** | API | Env-driven strict CORS allowlist + security headers middleware |
| R-06 | No rate limiting on auth, uploads, or LLM/SQL queries | **HIGH** | API | Thread-safe sliding-window rate limiter (per-IP & per-user) returning `429` + `Retry-After` |
| R-07 | No global sanitized exception handler or request ID logging | **HIGH** | Ops/Sec | Request-ID middleware, structured JSON logger (secret redaction), global `Exception` / `HTTPException` handlers |
| R-08 | Hardcoded `localhost` Ollama URL & model in `main.py` | **MEDIUM** | Config | Centralized validated `AppSettings` reading `OLLAMA_*`, `CORS_*`, `APP_ENV`, `AUTH_*`, `RATE_LIMIT_*` |
| R-09 | SQLite single-instance locking & ephemeral filesystem risk | **HIGH** | Storage | Document PostgreSQL + Object Storage migration path; enforce persistent volumes & backup/restore verification script |
| R-10 | Zero backup/restore automation or verification | **HIGH** | DR | Implement `backend/scripts/backup_restore.py` with SQLite online backup API, upload archive, SHA-256 manifest, and isolated restore test |
| R-11 | Missing liveness/readiness probes & degraded LLM status separation | **MEDIUM** | Ops | Add `/health/live`, `/health/ready`, and enhance `/health` with explicit `model_status` (`ready` vs `degraded`) |
| R-12 | Ollama / `qwen2.5:1.5b` absent on host | **BLOCKER (Release)** | ML/LLM | Remains **Phase 8.2 BLOCKED**; document multi-option model deployment strategy without fabricating live results |
| R-13 | `backend/venv` & `frontend/node_modules` absent on this clone | **MEDIUM** | Build/CI | Recreate isolated dependencies where possible or document exact blocker clearly |
| R-14 | Single-process in-memory rate limiter & relationship cache | **MEDIUM** | Scale | Document Redis/shared-store requirement before horizontal multi-worker scaling |

---

## 4. Protected Components & Constraints

The following remain strictly protected during Phase 9:
- `backend/language/`
- `backend/conversation/`
- `backend/intelligence/query_ir.py`
- `backend/llm/` (except confirming env-based config passed into `QwenClient(...)` from `main.py` — no change to `backend/llm/` files!)
- SQL generation and validation logic (`backend/sql/`)
- `backend/evaluation/datasets/english_telugu_nl2sql.jsonl`
- Phase 8 visual design system and UI layouts
- Existing read-only SQL execution controls (`backend/database/query_executor.py`)
- Production DB and uploaded datasets (absent on this clone; never overwritten or created as default 0-byte DB during tests)

*Note: Zero production deployment or public exposure will be performed during Phase 9.*
