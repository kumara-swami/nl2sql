# Phase 9.1 — Docker, TLS & Staging Validation Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Public Deployment Status:** **NOT performed** (awaiting selected hosting provider, valid TLS, and Phase 8.2 live Qwen acceptance)

---

## 1. Docker CLI Availability (Blocker for Live Build)

| Check | Result |
|---|---|
| `Get-Command docker` | **Not found** — Docker Desktop / Docker CLI is not installed on this host |
| `docker --version` | Failed (`CommandNotFoundException`) |
| `docker compose config` | **NOT EXECUTED** (Docker CLI absent) |
| `docker compose build` | **NOT EXECUTED** (Docker CLI absent) |
| Local container smoke test | **NOT EXECUTED** (Docker CLI absent) |

Per Phase 9.1 instructions, **no Docker build or container runtime success is claimed**. Static review findings are documented below.

---

## 2. Static Validation of Deployment Artifacts

| Artifact | Check | Status | Notes |
|---|---|---|---|
| `backend/Dockerfile` | Base image | PASS | `python:3.13-slim` |
| `backend/Dockerfile` | Non-root execution | PASS | Dedicated `nl2sql` group & user (`USER nl2sql`) |
| `backend/Dockerfile` | Persistent storage mount | PASS | `VOLUME ["/data"]`, `NL_TO_SQL_DATA_DIR=/data` |
| `backend/Dockerfile` | Single worker for SQLite | PASS | `--workers 1` (prevents multi-worker SQLite lock contention) |
| `backend/Dockerfile` | Healthcheck | PASS | Probes `/health/live` (fast, zero DB/Ollama I/O) |
| `backend/Dockerfile` | Proxy headers | PASS | `--proxy-headers` enabled for TLS reverse-proxy deployments |
| `frontend/Dockerfile` | Multi-stage build | PASS | `node:24-alpine` (`npm ci` + `npm run build`) → `nginx:1.27-alpine` |
| `frontend/Dockerfile` | Build-time API URL | PASS | `ARG VITE_API_BASE_URL` passed explicitly (no secrets in `VITE_*`) |
| `frontend/Dockerfile` | Healthcheck | PASS | Probes `/healthz` |
| `frontend/nginx.conf` | Security headers | PASS | `server_tokens off`, `nosniff`, `DENY`, `Referrer-Policy`, `Permissions-Policy`, `CSP`, immutable cache on `/assets/`, SPA fallback |
| `docker-compose.yml` | Ollama isolation | PASS | Port `11434` is **NOT published**; attached only to `model_internal` (`internal: true`) |
| `docker-compose.yml` | Persistent volumes | PASS | Named volumes `nl2sql_data:/data` and `ollama_models:/root/.ollama` |
| `docker-compose.yml` | Localhost port binding | PASS | `127.0.0.1:8000:8000` & `127.0.0.1:8080:8080` (not exposed directly to `0.0.0.0` host network) |
| `docker-compose.yml` | Env & secret handling | PASS | Uses optional untracked `.env`; zero hardcoded passwords/keys |
| `.dockerignore` | Excludes secrets & data | PASS | Excludes `.git`, `.env*`, `backups`, `backend/databases`, `backend/uploaded_datasets`, `node_modules`, `venv` |

**Minor finding noted for future Nginx tightening:** `frontend/nginx.conf` currently runs Nginx master as default container root (typical for official `nginx:1.27-alpine` listening on `8080`); switching to `nginxinc/nginx-unprivileged:1.27-alpine` is optional hardening when Docker CI is available. Also `connect-src` in `frontend/nginx.conf` includes `http://127.0.0.1:8000 http://localhost:8000` for local Compose — tighten to the exact `https://<api-domain>` in production.

---

## 3. TLS, Reverse-Proxy & Staging Readiness Review

| Requirement | Current State | Verification / Action Pending |
|---|---|---|
| HTTPS termination & HTTP→HTTPS redirect | Documented in `PHASE_9_DEPLOYMENT_GUIDE.md` | **Pending** — configure Caddy / Nginx / cloud ingress with CA-issued TLS cert (Let's Encrypt / ACM); self-signed certs are NOT accepted as public TLS |
| Secure cookies in production | Enforced in `backend/config.py` | **Verified by unit tests** — `APP_ENV=production` refuses `COOKIE_SECURE=false` |
| Strict CORS allowlist | Enforced in `backend/config.py` | **Verified by unit tests** — rejects `*`, `http://`, and `localhost` in production |
| CSRF protection on cookie endpoints | Added & tested in Phase 9.1 | **Verified by unit tests** — `Origin` + `Sec-Fetch-Site` checks on `/auth/refresh` and `/auth/logout` |
| Public exposure of API / Ollama ports | `docker-compose.yml` binds to `127.0.0.1` only; Ollama internal-only | **Pending staging firewall verification** |
| Health / readiness probes | `/health/live`, `/health/ready`, `/health` implemented | **Verified** — distinguishes `model_status: "degraded"` from DB failure (`503`) |
| External monitoring & alerting | Structured JSON logs + `audit_events` implemented | **Pending** — connect log shipper (Loki/Datadog/CloudWatch) & backup exit-code alerting |
| Multi-worker / multi-instance limits | Rate limiter (`SlidingWindowRateLimiter`), relationship confirmation dicts, and SQLite DBs are **process-local** | Retain `--workers 1` on SQLite; migrate to **PostgreSQL + Redis + S3** before horizontal scaling |

---

## 4. Remaining Staging / Deployment Blockers

1. **Docker not installed on this host:** Run `docker compose config` and `docker compose build` on a Docker-enabled CI/staging runner.
2. **No hosting provider selected:** Staging/production deployment with real DNS, CA-issued TLS, and secret manager remains pending.
3. **Phase 8.2 live Qwen verification remains BLOCKED:** Ollama + `qwen2.5:1.5b` unavailable on this host.
