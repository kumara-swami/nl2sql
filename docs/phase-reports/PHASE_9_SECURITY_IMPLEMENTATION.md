# Phase 9 — Security Implementation Specification

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Phase Scope:** Authentication, RBAC, Workspace Isolation, API Hardening, Secrets & Observability

---

## 1. Authentication Architecture (`backend/security/passwords.py`, `backend/security/auth_service.py`)

### Chosen Approach & Rationale
Rather than stateless JWTs (which suffer from revocation latency, secret-rotation complexity, and algorithm-confusion pitfalls), Phase 9 implements **DB-backed opaque CSPRNG session tokens with OpenSSL `scrypt` password hashing**:

- **Password hashing:** Python stdlib OpenSSL `hashlib.scrypt` (`n=16384`, `r=8`, `p=1`, `dklen=32`, 16-byte per-user `secrets.token_bytes(16)` salt). Stored as self-describing `scrypt$n=16384,r=8,p=1$<salt_b64>$<hash_b64>`. Verified in constant time via `hmac.compare_digest`. Zero custom cryptography.
- **Password policy:** Enforces 10–128 chars, uppercase, lowercase, digit, special character, non-whitespace, and rejects email-username substrings.
- **Access & refresh tokens:** Generated via `secrets.token_urlsafe(32)` (256 bits of entropy). Only **SHA-256 hex digests** (`hash_token`) are persisted in `auth_sessions` — a database read leak cannot replay live tokens.
- **Token lifecycle & refresh rotation:**
  - Access token TTL: `30 min` default (`15 min` in `.env.production.example`), kept strictly **in memory** on the frontend (never written to `localStorage` or logged).
  - Refresh token TTL: `7 days` default, issued as `HttpOnly; SameSite=Lax; Path=/auth` cookie (`Secure=true` enforced in production).
  - `POST /auth/refresh` atomically revokes the old session and issues a fresh access/refresh pair.
  - `POST /auth/logout` immediately revokes the server-side session and clears the cookie.
- **Account status & brute-force lockout:** Accounts support `active`, `disabled`, and `locked`. Five consecutive failed logins lock the account for 15 minutes (`AUTH_MAX_LOGIN_FAILURES`, `AUTH_LOCKOUT_MINUTES`). Login returns an identical generic `401` for unknown emails and wrong passwords (with dummy `scrypt` verify for uniform timing).
- **Initial admin bootstrap:** Set `ADMIN_BOOTSTRAP_EMAIL` + `ADMIN_BOOTSTRAP_PASSWORD` via secret manager at startup; otherwise only the very first registered user on an empty database is promoted to `admin`, and all subsequent registrations are unprivileged `user` accounts with their own private workspace.

### Security Trade-offs
- **Single-instance SQLite note:** DB-backed sessions require one read per authenticated request. For single-instance SQLite this adds <1 ms; for multi-instance production, migrate `auth_sessions` to PostgreSQL or Redis.
- **CSRF note:** State-changing API calls require an `Authorization: Bearer <token>` header (never auto-sent by browsers), while the `HttpOnly` refresh cookie uses `SameSite=Lax` and is restricted to `Path=/auth`.

---

## 2. Role-Based Access Control (RBAC) & Workspace Isolation

### Roles & Permission Matrix (Backend-Enforced)

| Capability | `admin` (Global) | `owner` (Workspace) | `member` (Workspace) | Non-Member |
|---|---|---|---|---|
| Manage users / view security audit events (`/admin/*`) | ALLOW | 403 | 403 | 403 |
| List workspaces (`GET /workspaces`) | All | Own / joined only | Own / joined only | Empty / own only |
| Create workspace (`POST /workspaces`) | ALLOW | ALLOW (becomes owner) | ALLOW (becomes owner) | ALLOW (becomes owner) |
| Read workspace details / select | ALLOW | ALLOW | ALLOW | 403 |
| Manage workspace members (`/workspaces/{id}/members`) | ALLOW | ALLOW | 403 | 403 |
| Upload / multi-upload datasets | ALLOW | ALLOW | 403 | 403 |
| Soft-delete / restore datasets | ALLOW | ALLOW | 403 | 403 |
| Read datasets / schema / profile | ALLOW | ALLOW | ALLOW | 403 |
| List relationships | ALLOW | ALLOW | ALLOW | 403 |
| Confirm / reject relationships | ALLOW | ALLOW | 403 | 403 |
| Create / read / reset / delete conversations | ALLOW | ALLOW | ALLOW | 403 |
| Execute NL-to-SQL queries (`/query`, `/messages`) | ALLOW | ALLOW | ALLOW | 403 |

### Cross-User & Cross-Workspace Isolation Guarantees
- Every protected endpoint resolves the authenticated `AuthenticatedUser` via `Depends(get_current_user)` and checks workspace membership against `auth_service.require_workspace_role(...)` on the backend.
- Single-item routes (`/datasets/{id}`, `/datasets/{id}/schema`, `/datasets/{id}/profile`, `DELETE`, `/restore`) look up the dataset's **actual** `workspace_id` and verify caller permission — changing or omitting `workspace_id` never bypasses isolation.
- Conversation routes verify both caller membership in `workspace_id` AND conversation ownership within `workspace_id` (`DatasetRegistry` raises `CrossWorkspaceAccessError` → `403`).
- `POST /query` never falls back to another user's global `active_workspace_id`.

---

## 3. API Security Hardening (`backend/security/middleware.py`, `backend/main.py`, `backend/dataset/uploader.py`)

| Control | Implementation |
|---|---|
| **Strict CORS** | Env-driven `CORS_ALLOWED_ORIGINS`; explicit methods (`GET, POST, PUT, PATCH, DELETE, OPTIONS`) & headers (`Authorization, Content-Type, X-Request-ID`); wildcard `*` and HTTP/localhost rejected in production. |
| **Security Headers** | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`, `Cache-Control: no-store` on `/auth/*` & `/admin/*`, `Strict-Transport-Security` when `COOKIE_SECURE=true` / production. |
| **Request Size Cap** | `RequestContextMiddleware` rejects `Content-Length > MAX_REQUEST_BODY_BYTES` (default `30 MB`) with `413` before buffering. |
| **Rate Limiting** | Thread-safe sliding-window limiter with separate buckets: `auth` (`20/min`), `upload` (`20/min`), `query` (`30/min`), `default` (`120/min`); returns `429` + `Retry-After`. *(Single-process; use Redis before multi-worker scaling.)* |
| **Upload Hardening** | Fixed `backend/dataset/uploader.py`: rejects NUL/traversal (`..`), sanitizes filename stem to `[A-Za-z0-9_-]{1,64}` (blocks Windows reserved device names), enforces `is_path_within_directory(file_path, UPLOAD_DIRECTORY)`, retains 25 MB streaming cap, extension allowlist, and magic-byte/content validation. |
| **Error Sanitization** | Global `HTTPException` handler strips Windows/POSIX absolute paths (`_sanitize_public_error`) and attaches `X-Request-ID`. Unexpected exceptions return generic `500` JSON with `request_id` (no stack trace or paths). Removed `registry_path` leak from `GET /health`. |
| **API Docs Exposure** | `/docs`, `/redoc`, `/openapi.json` disabled automatically when `APP_ENV=production` (`EXPOSE_API_DOCS=false`). |
| **SQL Security Preserved** | Zero changes to `backend/sql/` or `backend/database/query_executor.py` — read-only URI (`mode=ro`), `PRAGMA query_only=ON`, allowlist authorizer, progress-handler timeout (`10s`), concurrency semaphore (`4`), AST/depth/join/row/col limits, and parameterization remain completely intact. |

---

## 4. Structured Logging, Audit Events & Health Probes

- **Structured JSON Logger (`JsonLogFormatter`):** Emits `timestamp`, `level`, `logger`, `request_id`, `user_id` (when authenticated), `method`, `path`, `status_code`, `latency_ms`, `client_ip`, and automatically redacts any keys matching `password|passwd|secret|token|authorization|cookie|api_key|credential|raw_rows`.
- **Audit Events Table (`audit_events`):** Records login success/failure, registration, logout, missing/invalid tokens, RBAC denials, workspace creation/member changes, dataset delete/restore, and admin user status/role changes (never passwords, tokens, or raw dataset rows).
- **Health & Readiness Endpoints:**
  - `GET /health/live` — Fast process liveness probe (`200 {"status": "alive"}`, no DB/Ollama I/O).
  - `GET /health/ready` — Verifies metadata DB (`503` if down) and explicitly distinguishes `model_status: "ready"` vs `"degraded"` (`200` when backend DB is healthy even if Ollama is offline).
  - `GET /health` — Backward-compatible endpoint with `model_status`, `auth_enabled`, `registry_ready`, sanitized Ollama status, and **no internal filesystem paths**.

---

## 5. Secrets & Environment Management

Centralized strict validation in `backend/config.py`:
- Templates added: `.env.example`, `backend/.env.development.example`, `backend/.env.staging.example`, `backend/.env.production.example`, `frontend/.env.example` (`.gitignore` updated to track `*.example` while ignoring real `.env` files).
- Startup **fails fast** (`ConfigurationError`) in `production` if: `CORS_ALLOWED_ORIGINS` uses `*`, `http://`, or `localhost`; `AUTH_ENABLED=false`; `COOKIE_SECURE=false`; `OLLAMA_BASE_URL` is missing or `localhost`; or bootstrap admin vars are half-configured.
- Frontend (`frontend/src/services/api.js`) exposes **no secrets** and sets `API_CONFIG_MISSING` warning in production builds if `VITE_API_BASE_URL` is omitted (no silent production fallback to `127.0.0.1`).
