# Phase 9 — Security & Regression Test Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Backend Python:** `backend/venv` (Python `3.13.9`, exact `requirements.txt` + `httpx==0.28.1`)  
**Frontend Node:** `node v24.18.0`, `npm.cmd 11.16.0`  
**Live Qwen (Phase 8.2):** **NOT EXECUTED** (`ollama` / `qwen2.5:1.5b` unavailable on this host)

---

## 1. Summary of Executed Verification Runs

| Suite | Command | Result | Duration |
|---|---|---|---|
| **Full Backend Regression + Phase 9 Security** | `backend\venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v` | **`338` tests: `337` passed, `0` failed, `0` errors, `1` skipped (`OK`)** | `90.611 s` |
| **Frontend ESLint** | `npm.cmd --prefix frontend run lint` | **PASS** (`0` errors, `0` warnings) | — |
| **Frontend Production Build** | `npm.cmd --prefix frontend run build` | **PASS** (`114` modules, `0` chunk warnings, initial JS `257.08 kB` / `79.89 kB` gzip) | `1.11 s` |
| **Protected Source Hashes** | SHA-256 vs `backups/phase9_baseline_hashes_20261223_135721.txt` | **PASS** (`25 / 25` files, `0` mismatches) | — |

### Skipped Test (Honest Reason)
- `test_legacy_default_database_bootstrapped_after_genuine_startup` — skipped because the original gitignored production `backend/databases/nl_to_sql.db` (`hospital` / `hospital_data_1`) is absent on this clone. Mitigated by passing `test_synthetic_legacy_default_database_bootstrapped_after_genuine_startup`.

---

## 2. Phase 9 Security Test Coverage (`backend/tests/test_phase9_security_and_readiness.py`)

All `10` new test methods passed inside the `338`-test run:

| Requirement | Test Coverage | Result |
|---|---|---|
| 1. Unauthenticated API access | `GET /workspaces`, `/datasets`, `/schema`, `/admin/users`, `/auth/me`, `POST /query` without token → `401` | **PASS** |
| 2. Invalid token | Garbage bearer token on `/workspaces` → `401` | **PASS** |
| 3. Expired token | Expired DB session (`expire_session_for_testing`) → `401` | **PASS** |
| 4. Login / logout / refresh rotation / disabled account | Generic `401` prevents email enumeration; refresh rotates token pair & invalidates old token; logout revokes session immediately; disabled user rejected (`401`) | **PASS** |
| 5. RBAC restrictions | Non-admin denied `/admin/users` & `/admin/audit-events` (`403`); workspace `member` can read/list but denied upload/delete/confirm/reject/members (`403`) | **PASS** |
| 6. Cross-user workspace isolation | Bob denied (`403`) on Alice's workspace, dataset list, dataset ID (with/without `workspace_id`), schema, relationships, delete, conversation, messages, and query; Alice's workspace absent from Bob's `GET /workspaces` | **PASS** |
| 7. Password policy & hashing | Rejects short, missing upper/lower/digit/special, and email-username substring; `scrypt$` salted hashes differ per call, never store plaintext, verify cleanly | **PASS** |
| 8. Malformed file upload | Binary `PK\x03\x04` masquerading as CSV → `400` | **PASS** |
| 9. Path traversal upload | `../../etc/passwd.csv` (and `../...`, `../../...` in `test_26`) → `400` | **PASS** |
| 10. Oversized upload | `Content-Length: 50 MB` exceeds `MAX_REQUEST_BODY_BYTES` → `413` | **PASS** |
| 11. Rate limiting | Auth bucket triggers `429` + `Retry-After` after configured threshold | **PASS** |
| 12. SQL destructive-operation rejection | Stubbed `DROP TABLE` rejected with `error_category="sql_validation_failure"` (Phase 5 controls intact) | **PASS** |
| 13. Sensitive info leakage | `/health` omits `registry_path`; `404`/`500` omit filesystem paths and stack traces; `config_snapshot.json` redacts secret values | **PASS** |
| 14. Security headers & Request-ID | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `X-Request-ID` verified on responses | **PASS** |
| 15. Environment validation | Production config rejects `*`, `http://`, `localhost` CORS, `AUTH_ENABLED=false`, `COOKIE_SECURE=false`, localhost/missing `OLLAMA_BASE_URL` | **PASS** |
| 16. Backup & isolated restore | Online SQLite backup, `0`-byte `nl_to_sql.db` skipped cleanly, SHA-256 + `PRAGMA integrity_check` pass, uploads ZIP verified, isolated restore row equality confirmed, non-empty overwrite refused | **PASS** |

---

## 3. Existing Tests Updated for Authentication (No Tests Removed)

Because real authentication is now enforced on all protected endpoints (`AUTH_ENABLED=true`, zero production bypass headers), existing API tests were updated using `backend/tests/auth_test_helper.py` (`make_admin_headers`), which creates a **real** admin account (`scrypt` + DB-backed session token) in each isolated test registry:

1. **TestClient fixtures (`13` files):** `test_integrated_pipeline.py`, `test_phase1_1_prompt_and_inference.py`, `test_phase1_regressions.py` (no change needed — tests public `/health`), `test_phase2_dataset_management.py`, `test_phase3_1_relationship_lifecycle.py`, `test_phase3_schema_intelligence.py`, `test_phase4_1_1_boolean_and_having.py`, `test_phase4_1_semantic_stabilization.py`, `test_phase4_advanced_text_to_sql.py`, `test_phase5_sql_security.py`, `test_phase6_conversational.py`, `test_phase7_1_multilingual_regression.py`, `test_phase7_multilingual.py`, `test_phase8_1_language_override.py`.
2. **Genuine Uvicorn subprocess restart tests (`4` files):** `test_phase2_2_genuine_restart.py`, `test_phase3_schema_intelligence.py`, `test_phase3_1_relationship_lifecycle.py`, `test_phase6_conversational.py` — updated to `POST /auth/register` on Process 1 and `POST /auth/login` on Process 2, additionally proving user accounts, `scrypt` hashes, and workspace ownership survive genuine OS restarts!
3. **`test_phase2_2_genuine_restart.py`:** Updated health assertion from removed `registry_path` (path-leak fix) to `registry_ready: True`.
4. **`test_phase2_dataset_management.py` (`test_26`):** Updated to assert parent-traversal filenames (`../`, `../../`) are strictly **rejected with HTTP `400`** (stronger security than silent flattening), while unsafe non-traversal punctuation (`123;DROP TABLE x;--.csv`, `select from where!.csv`) still produces safe storage & SQL table names.
5. **`test_phase3_1_relationship_lifecycle.py` (`_spawn_uvicorn`):** Fixed a pre-existing un-drained `subprocess.PIPE` deadlock (`stdout`/`stderr` → `subprocess.DEVNULL`) surfaced when structured JSON logs filled the 4 KB Windows pipe buffer.

---

## 4. Notable Findings During Testing

1. **Performance optimization discovered & applied:** `AuthService.initialize()` initially re-ran `create_all()` on every request; caching `self._initialized_path` and throttling `last_used_at` writes to once per 60 seconds removed redundant SQLite DDL/write overhead.
2. **Frontend ESLint catch resolved:** Refactored `AdminPage.jsx` initial fetch into an effect-scoped async helper to satisfy React 19 `react-hooks/set-state-in-effect`.
3. **Zero-byte `backend/databases/nl_to_sql.db` reproduced empirically:** Running legacy `with TestClient(main.app):` tests triggered `_lifespan` → `ensure_default_workspace()` → `ensure_sqlite_database_file()`, creating an empty `0`-byte `backend/databases/nl_to_sql.db` (`2026-12-23 14:05:23`). Left untouched and documented — **not** a production DB.
4. **Dependency advisory note:** `npm ci` reported `9` vulnerabilities (`4 moderate, 3 high, 2 critical`) across the existing frontend lockfile; audit and upgrade before public launch.

---

## 5. Checks Not Executed in This Environment

- Live Qwen (`qwen2.5:1.5b`) end-to-end tests (**Phase 8.2 BLOCKED** — Ollama absent).
- Playwright/Edge visual inspection of new `AuthPage` and `AdminPage` routes.
- Docker image builds (`backend/Dockerfile`, `frontend/Dockerfile`) / `docker compose config`.
- Staging HTTPS reverse-proxy and external log/alerting integration.
