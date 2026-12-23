# Phase 9 — Model Serving & Deployment Guide

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Deployment Status:** **Prepared (NOT publicly deployed)**  
**Release Prerequisite:** **Phase 8.2 (Live Qwen 2.5 1.5B verification) remains BLOCKED / PENDING**

---

## 1. End-to-End Target Architecture

```text
Browser (HTTPS)
   │
   ▼
Frontend (React 19 SPA served via Nginx / Static CDN)
   │  HTTPS + Bearer Token (in memory) + HttpOnly Refresh Cookie
   ▼
Reverse Proxy / TLS Terminator (HTTPS only, HSTS, request limits)
   │
   ▼
Backend API (FastAPI + Uvicorn --workers 1 for SQLite)
   ├── Authentication & RBAC (scrypt + DB-backed SHA-256 sessions + audit_events)
   ├── SQL Validation & Read-Only Executor (Phase 5 controls preserved)
   ├── Structured JSON Logging + Request-ID + Rate Limiting
   │
   ├──► Persistent Volume (/data)
   │      ├── databases/registry.db (+ users, sessions, workspaces, conversations)
   │      ├── databases/workspaces/*.db (per-workspace analytical SQLite DBs)
   │      └── uploaded_datasets/ (raw CSV/XLSX/XLS uploads)
   │
   └──► Internal Private Network ONLY (NEVER public internet)
          └── Ollama Service (qwen2.5:1.5b, persistent model volume /root/.ollama)
```

---

## 2. Ollama & `qwen2.5:1.5b` Deployment Strategy Comparison

| Factor | Option A: Co-hosted alongside Backend | Option B: Separate Persistent Compute VM/Node | Option C: Managed / Dedicated Model-Serving API |
|---|---|---|---|
| **RAM Needed (`qwen2.5:1.5b`, Q4 + `num_ctx=4096`)** | 4–8 GB shared (backend + OS + model ≈ 3–5 GB peak) | 4–8 GB dedicated (cleaner isolation) | Managed externally |
| **CPU / GPU** | 4+ modern vCPUs (CPU: ~15–38 s/query from Phase 7.1) or small GPU | Dedicated CPU or T4/L4 GPU (~0.5–3 s/query) | Provider-managed GPU |
| **Inference Latency** | High on CPU; low on local GPU | Same + ~1–5 ms internal VPC hop | Lowest (dedicated GPU) + external network RTT |
| **Network Security** | Loopback / internal Docker bridge (`internal: true`) | Private VPC / WireGuard / mTLS only — **never public `11434`** | HTTPS + API key/JWT via secret manager |
| **Persistent Model Storage** | Named volume (`ollama_models:/root/.ollama`, ~1–2 GB) | Dedicated persistent disk (~10 GB) | Managed by provider |
| **Concurrent Capacity** | Low (`1–2` concurrent CPU inferences) | Moderate (scales independently of API) | High (autoscaling) |
| **Deployment Complexity** | Low (single Compose stack) | Medium (two VMs + private network) | Low ops, higher vendor lock-in |
| **Estimated Monthly Cost (Indicative)** | ~$20–$40 (4 vCPU / 8 GB VPS) | ~$40–$80+ (API VM + model VM) or GPU VM ~$150+ | Pay-per-token / dedicated endpoint pricing |

### Recommendation
- **Do NOT** assume a serverless frontend host (Vercel, Netlify, Cloudflare Pages) can run Ollama.
- **Staging / Pilot:** **Option A** (single persistent VPS running `docker-compose.yml` with internal-only `model_internal` Docker network and persistent volumes).
- **Production with real concurrency:** **Option B** (separate persistent GPU/CPU compute host on a private VPC) — allows scaling API replicas (once migrated to PostgreSQL) independently of the model.
- **Do NOT** expose port `11434` to the public internet under any option.
- **Note:** Phase 8.2 live verification with `qwen2.5:1.5b` MUST pass before any production launch.

---

## 3. Hosting Platform Comparison (Provider-Neutral)

Because no specific cloud provider has been selected yet, below is a neutral comparison tailored to this app's **persistent storage + Ollama + HTTPS** requirements:

| Component | Suitable Options | Critical Requirement |
|---|---|---|
| **Frontend SPA** | Static CDN (Cloudflare Pages / Netlify / Vercel / S3+CloudFront) or Nginx container | Build with `VITE_API_BASE_URL=https://<api-domain>`; never embed secrets in `VITE_*` |
| **Backend API** | Persistent VM (EC2/GCE/Azure/DO/Hetzner), Fly.io (with volume), Railway, Render (with disk), or Kubernetes | Must mount persistent disk at `/data` (if SQLite) and reach private Ollama URL |
| **Database (Phase 9+ scale)** | Managed PostgreSQL (RDS / Cloud SQL / Supabase / Neon) | Needed before running >1 backend worker/instance |
| **Uploaded Files (scale)** | S3 / GCS / Azure Blob / Cloudflare R2 | Encrypted, versioned, private buckets |
| **Ollama (`qwen2.5:1.5b`)** | Same VM (Option A) or private GPU/CPU VM (Option B) | Persistent `/root/.ollama` volume; private network only |

---

## 4. Repository Deployment Artifacts Created

- `.env.example` — Root reference template (no real secrets).
- `backend/.env.development.example`, `backend/.env.staging.example`, `backend/.env.production.example`.
- `frontend/.env.example`.
- `.dockerignore` — Excludes `.git`, real `.env*`, `backups/`, `databases/`, `uploaded_datasets/`, `node_modules/`, `venv/`.
- `backend/Dockerfile` — Non-root `nl2sql` user, `/data` persistent volume, `/health/live` healthcheck, `--workers 1` for SQLite safety.
- `frontend/Dockerfile` + `frontend/nginx.conf` — Multi-stage Vite build served by hardened Nginx (`server_tokens off`, security headers, `/healthz`).
- `docker-compose.yml` — Staging/self-hosted stack binding ports strictly to `127.0.0.1` with `ollama` isolated on `model_internal` (`internal: true`) and persistent named volumes (`nl2sql_data`, `ollama_models`).

---

## 5. Required Environment Variables

| Variable | Required in Prod | Default (Dev) | Purpose |
|---|---|---|---|
| `APP_ENV` | Yes (`production`) | `development` | Enables strict startup validation |
| `NL_TO_SQL_DATA_DIR` | Yes (`/data`) | `backend/` | Persistent root for DBs & uploads |
| `CORS_ALLOWED_ORIGINS` | Yes (HTTPS, no `*`/localhost) | `http://localhost:5173,...` | Strict CORS allowlist |
| `AUTH_ENABLED` | Yes (`true`) | `true` | Forced `true` in staging/prod |
| `ALLOW_PUBLIC_REGISTRATION` | Optional (`false` recommended) | `true` | Restrict signup in prod |
| `COOKIE_SECURE` | Yes (`true`) | `false` | HTTPS-only refresh cookie |
| `COOKIE_SAMESITE` | Optional (`lax`) | `lax` | CSRF protection (`none` requires `COOKIE_SECURE=true`) |
| `ACCESS_TOKEN_TTL_MINUTES` | Optional (`15–30`) | `30` | Short-lived in-memory access token TTL |
| `REFRESH_TOKEN_TTL_DAYS` | Optional (`7`) | `7` | Refresh cookie & session TTL |
| `OLLAMA_BASE_URL` | Yes (non-localhost) | `http://localhost:11434` | Private Ollama endpoint |
| `OLLAMA_MODEL` | Yes | `qwen2.5:1.5b` | Configured model tag |
| `ADMIN_BOOTSTRAP_EMAIL` / `ADMIN_BOOTSTRAP_PASSWORD` | Optional (pair) | Unset | Inject via secret manager for initial admin |
| `EXPOSE_API_DOCS` | Optional (`false`) | `true` | Hides `/docs`, `/redoc`, `/openapi.json` in prod |
| `TRUSTED_PROXY_HEADERS` | Optional (`true` behind proxy) | `false` | Enables `X-Forwarded-For` parsing for rate limits/logs |
| `LOG_FORMAT` / `LOG_LEVEL` | Optional | `json` / `INFO` | Structured JSON logs |
| `VITE_API_BASE_URL` | Yes (build-time) | Dev fallback `127.0.0.1:8000` | Public backend API base URL |

---

## 6. Monitoring & Alerting Setup (Not Yet Connected to External Tooling)

External monitoring infrastructure is **not** provisioned in this repository. Recommended production stack:
- **Log Aggregation:** Ship container JSON `stdout` logs to Grafana Loki, Datadog, CloudWatch Logs, or ELK; filter by `event`, `request_id`, `status_code`, `user_id`.
- **Probes:** Point load balancer liveness to `GET /health/live` and readiness to `GET /health/ready` (note: `model_status: "degraded"` returns HTTP `200` so API stays up for non-LLM tasks while alerting ops).
- **Recommended Alerts:** `5xx` rate >1%, `auth_login` failures spike, `rate_limit_exceeded` spike, `model_status == "degraded"` >2 min, backup script exit code `!= 0`, persistent disk usage >80%.

---

## 7. Staging Verification Checklist (Before Any Public Launch)

1. Complete **Phase 8.2 live Qwen verification** (English, Telugu/mixed, follow-up, visualization).
2. Populate untracked `.env` with real HTTPS origins, private `OLLAMA_BASE_URL`, and secret-manager admin credentials.
3. Run `docker compose up --build` on staging host behind TLS reverse proxy.
4. Pull model once: `docker compose exec ollama ollama pull qwen2.5:1.5b`.
5. Confirm `GET /health/ready` reports `status: "ready"`, `database_ready: true`, `model_status: "ready"`.
6. Run `backup_restore.py backup` + `restore` into an isolated directory and verify row counts & SHA-256.
7. Run external dependency vulnerability scan (`npm audit`, `pip-audit`) — note `npm ci` reported 9 advisories (`4 moderate, 3 high, 2 critical`) to review/upgrade prior to public launch.
