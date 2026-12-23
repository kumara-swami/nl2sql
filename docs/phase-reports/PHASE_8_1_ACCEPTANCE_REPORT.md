# Phase 8.1 — Visual QA, Live Qwen Integration & Acceptance Closure Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Phase Scope:** Phase 8.1 ONLY (Phase 9 NOT started)  
**Date:** 2026-12-23  
**Environment Report:** [PHASE_8_1_ENVIRONMENT_REPORT.md](./PHASE_8_1_ENVIRONMENT_REPORT.md)  
**Screenshots Directory:** `docs/phase-reports/phase8_1_screenshots/` (`24` genuine PNG screenshots + `qa_results.json`)

---

## 1. Environment Findings

- **Microsoft Edge:** Installed at `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` (version `159.0.4402.72`).
- **Google Chrome:** Not installed on this host.
- **Ollama / `qwen2.5:1.5b`:** **Not installed or running** (`ollama` absent from `PATH`, `%LOCALAPPDATA%\Programs\Ollama`, `C:\Program Files\Ollama`, and `%USERPROFILE%\.ollama`; `http://localhost:11434/api/tags` timed out). Per Phase 8.1 rules, no model was pulled or replaced.
- **Node.js / npm:** `v24.11.0` / `11.6.1` (`npm.cmd` / `npx.cmd`).
- **Python (`backend/venv`):** `Python 3.13.1` with `backend/requirements.txt` + `httpx==0.28.1`.
- **Isolated test environment:** Reused `scratch\phase8_live_data` (`academic_demo` with `students.csv` + `enrollments.csv`, `empty_sandbox`, `default`) via `NL_TO_SQL_DATA_DIR`.

---

## 2. Browser & Automation Configuration

- Installed `playwright==1.66.1` into an isolated scratch virtualenv (`scratch\pw_venv`) — **zero** new dependencies added to `frontend/package.json` or `backend/requirements.txt`, and **zero** Chromium binary download.
- Launched installed Microsoft Edge headlessly via `p.chromium.launch(channel="msedge", headless=True)` against the production Vite preview build (`http://127.0.0.1:5173`) backed by live isolated FastAPI (`http://127.0.0.1:8000`).

---

## 3. Viewports Actually Inspected (`40 / 40` Overflow Checks Clean)

All **8 views** (`dashboard`, `workspaces`, `datasets`, `dataset_detail`, `schema`, `assistant`, `history`, `settings`) were inspected at all **5 exact target viewports**:

| Viewport | Views Tested | Horizontal Overflow (`scrollWidth > innerWidth + 1`) | Result |
|---|---:|---|---|
| Desktop `1440 × 900` | 8 / 8 | `false` on all 8 (`1440 === 1440`) | **PASS** |
| Laptop `1024 × 768` | 8 / 8 | `false` on all 8 (`1024 === 1024`) | **PASS** |
| Tablet `768 × 1024` | 8 / 8 | `false` on all 8 (`768 === 768`) | **PASS** |
| Mobile `390 × 844` | 8 / 8 | `false` on all 8 (`390 === 390`) | **PASS** |
| Small mobile `360 × 800` | 8 / 8 | `false` on all 8 (`360 === 360`) | **PASS** |

### Interactive Browser Checks (All Passed)
- **Upload Dataset modal:** Opened cleanly, Escape key closed (`opened: true, closed_by_escape: true`).
- **Dataset Details tabs:** Distinct Sample Values loaded real CSV values (`dataset_detail_samples_loaded: true`).
- **Workspace switching isolation:** Switched `academic_demo` → `empty_sandbox` (`"No datasets in this workspace"`, zero `students.csv` leakage) → back to `academic_demo` (`restored_academic: true`).
- **Offline-Ollama HTTP 503 handling:** SQL Assistant displayed friendly `LLM Service Unavailable` banner with collapsible technical details and Dismiss button (`assistant_graceful_503_ollama_offline: true`).
- **Mobile navigation drawer (`390 × 844`):** Opened cleanly, Escape key closed (`opened: true, closed_by_escape: true`).

---

## 4. Screenshot Filenames (`docs/phase-reports/phase8_1_screenshots/`)

24 genuine PNG screenshots captured directly from headless Microsoft Edge:

1. `dashboard_desktop_1440x900.png`
2. `workspaces_desktop_1440x900.png`
3. `datasets_desktop_1440x900.png`
4. `dataset_detail_desktop_1440x900.png`
5. `schema_desktop_1440x900.png`
6. `assistant_desktop_1440x900.png`
7. `history_desktop_1440x900.png`
8. `settings_desktop_1440x900.png`
9. `datasets_upload_modal_desktop_1440x900.png`
10. `schema_relationships_desktop_1440x900.png`
11. `schema_tables_desktop_1440x900.png`
12. `assistant_offline_error_desktop_1440x900.png`
13. `dashboard_laptop_1024x768.png`
14. `schema_laptop_1024x768.png`
15. `dashboard_tablet_768x1024.png`
16. `datasets_tablet_768x1024.png`
17. `schema_tablet_768x1024.png`
18. `dashboard_mobile_390x844.png`
19. `datasets_mobile_390x844.png`
20. `schema_mobile_390x844.png`
21. `assistant_mobile_390x844.png`
22. `dashboard_small_mobile_360x800.png`
23. `assistant_small_mobile_360x800.png`
24. `mobile_drawer_390x844.png`

---

## 5. Visual Defects Discovered & 6. Fixes Implemented

Visual inspection of the initial Edge screenshots uncovered 4 genuine UI defects (plus the Vite chunk warning). All were fixed cleanly and re-verified with a second full Playwright Edge pass:

| # | Defect Observed | Root Cause | Fix Applied | Re-Verified |
|---|---|---|---|---|
| 1 | Raw Python `HTTPConnectionPool(... [WinError 10061] ...)` overflowed right edge of Dashboard warning card on `390px` mobile | `DashboardPage` interpolated raw `health.ollama.error` directly into alert body text | Passed raw error to `ErrorBanner`'s collapsible `technical` field with friendly summary message; added `overflow-wrap: anywhere` on `.alert-body` / `.diag-box` and `flex-wrap: wrap` on `.alert` at `≤ 640px` | **PASS** (`dashboard_mobile_390x844.png`) |
| 2 | Raw Python `HTTPConnectionPool(...)` shown inline in Settings status card | Same inline interpolation in `SettingsPage.jsx` | Replaced inline yellow box with `<ErrorBanner>` using collapsible technical details | **PASS** (`settings_desktop_1440x900.png`) |
| 3 | Selected workspace showed redundant `✓ Active` and `active` badges side by side | `WorkspacesPage.jsx` always rendered status badge even when `isActive` was true | Render `✓ Active` when selected, status badge otherwise | **PASS** (`workspaces_desktop_1440x900.png`) |
| 4 | SQL Assistant left conversation sidebar ended higher than main chat panel on desktop | `.assistant-sidebar` used `max-height: calc(100vh - 168px)` while `.assistant-main` used `min-height: 540px` | Aligned `.assistant-sidebar` to `height: 100%; min-height: 540px;` | **PASS** (`assistant_desktop_1440x900.png`) |
| 5 | Vite build emitted >500 kB single-chunk advisory (`600.47 kB`) | All 8 routes (including Chart.js) bundled eagerly | Added `React.lazy` + `Suspense` route-level code-splitting in `App.jsx` | **PASS** (initial JS `245.51 kB`, `0` warnings) |

---

## 7–10. Live Ollama / Qwen 2.5 1.5B Integration Checks

**Ollama is NOT installed or running on this machine** (no `ollama` executable, no `.ollama` directory, port `11434` closed). Per Phase 8.1 rules, **mocked outputs were NOT substituted for live-Qwen acceptance checks.**

| Workflow | Status | Notes |
|---|---|---|
| **7. English live-Qwen query** | **NOT EXECUTED (Environment Blocker)** | Requires local Ollama service with `qwen2.5:1.5b` |
| **8. Telugu / mixed live-Qwen query** | **NOT EXECUTED (Environment Blocker)** | Requires local Ollama service with `qwen2.5:1.5b` |
| **9. Conversational follow-up (live Qwen)** | **NOT EXECUTED (Environment Blocker)** | Requires local Ollama service with `qwen2.5:1.5b` |
| **10. Live chart rendering from Qwen output** | **NOT EXECUTED (Environment Blocker)** | Requires local Ollama service with `qwen2.5:1.5b` |

*What was verified live without Ollama:* Submitting a real query via the SQL Assistant UI against `POST /workspaces/academic_demo/conversations/{id}/messages` cleanly returns HTTP `503` (`model_unavailable`) and renders the friendly `LLM Service Unavailable` banner (`assistant_offline_error_desktop_1440x900.png`).

---

## 11. Language Override Regression Test Result

Created `backend/tests/test_phase8_1_language_override.py` (`5` tests) covering the Phase 8 `preferred_language=request.preferred_language` fix in `backend/main.py`:
- `test_request_level_preferred_language_supplied` (`en` query + `preferred_language="te"` → `response_language="te"`, `explanation.language="te"`) — **PASS**
- `test_request_level_preferred_language_omitted_uses_detected` — **PASS**
- `test_conversation_level_preference_retained_without_override` (`preferred_language="mixed"` retained) — **PASS**
- `test_per_message_override_supersedes_conversation_preference` (conv `"te"` overridden to `"en"`) — **PASS**
- `test_submit_conversation_message_forwards_preferred_language_argument` (spy verifying `QueryRequest.preferred_language`) — **PASS**

*(These tests use an isolated stub LLM strictly to verify HTTP/pipeline forwarding of `preferred_language` and are NOT reported as live-Qwen tests.)*

---

## 12. Backend Regression & Legacy DB Bootstrap Investigation

- **Command (run outside sandbox because restart tests spawn/stop real Uvicorn):**  
  `.\backend\venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v`
- **Result:** **`Ran 328 tests in 78.088s — OK (skipped=1)`**
  - `322` original tests + `5` new language-override tests + `1` new self-contained synthetic legacy DB bootstrap test (`test_synthetic_legacy_default_database_bootstrapped_after_genuine_startup` in `test_phase2_2_genuine_restart.py`, creating synthetic `hospital` + `hospital_data_1` tables in `tempfile.TemporaryDirectory()`).
  - **`327` passed, `0` failed, `0` errors, `1` skipped.**
- **Skipped test:** `test_legacy_default_database_bootstrapped_after_genuine_startup` — skipped honestly because the original gitignored production `backend/databases/nl_to_sql.db` is absent on this clone (a `0`-byte file created at `10:55:15` during Phase 8 testing exists and contains no tables; the test now skips cleanly on absent **or** 0-byte `nl_to_sql.db`).

---

## 13. Frontend Lint & Production Build

- **`npm.cmd run lint` (`eslint .`):** **PASSED** (`0` errors, `0` warnings).
- **`npm.cmd run build` (`vite build`):** **PASSED** in `291 ms` (`111` modules, **0 chunk-size warnings**):
  - `dist/assets/index-BFxYvkUK.js`: **`245.51 kB`** (`76.63 kB` gzip) — down from `600.47 kB` (`189.31 kB` gzip), **−59% initial JS payload**
  - `dist/assets/SQLAssistantPage-BobwxQz7.js`: `215.22 kB` (`73.96 kB` gzip) — lazy-loaded (includes Chart.js)
  - `dist/assets/ErrorBanner-CBGashTC.js`: `87.28 kB` (`30.35 kB` gzip)
  - `dist/assets/SchemaManagerPage-OuoSbMl-.js`: `19.52 kB` (`5.92 kB` gzip)
  - Remaining 5 routes: `5.63 kB`–`9.25 kB` each
  - `dist/assets/index-CsQ2xDd4.css`: `30.67 kB` (`6.16 kB` gzip)

---

## 14. Browser Console & Backend Error Observations

- **Uncaught JS page errors:** `0`
- **Failed network requests (`requestfailed`):** `0`
- **Console HTTP errors observed (both expected):**
  1. `HTTP 404` from `GET /schema?workspace_id=empty_sandbox` during workspace-isolation check (expected FastAPI response for an empty workspace with zero datasets).
  2. `HTTP 503` from `POST /workspaces/academic_demo/conversations/{id}/messages` during deliberate offline-Ollama check (expected `model_unavailable` response; handled gracefully in UI).

---

## 15. Performance Observations (Measured in Headless Edge)

| Metric | Before Code-Splitting | After Code-Splitting |
|---|---:|---:|
| Initial JS bundle (minified / gzip) | `600.47 kB` / `189.31 kB` | **`245.51 kB` / `76.63 kB`** |
| `domContentLoaded` (preview localhost) | `137 ms` | **`94 ms`** |
| `loadComplete` (preview localhost) | `137 ms` | **`95 ms`** |
| Route navigation settle (with `450 ms` wait) | `458–473 ms` | `460–475 ms` |
| Initial script wait incl. backend `networkidle` | `5,327 ms` | `5,353 ms` *(dominated by `/health` Ollama TCP connect timeout ~2s × 2)* |

---

## 16. Protected Source Hash Verification & 17. Production Data Preservation

- **Protected Phase 7.1 source files (`25 / 25`):** Byte-for-byte **identical** SHA-256 hashes vs `backups/phase8_protected_hashes_before.txt` (`backend/language/`, `backend/conversation/`, `backend/llm/`, `backend/sql/`, `backend/evaluation/`, `backend/intelligence/query_ir.py`).
- **Sole backend production-code edit:** 1 line in `backend/main.py` (`preferred_language=request.preferred_language,`, line 2857).
- **Production data:** Original `nl_to_sql.db` (hospital tables) and `backend/uploaded_datasets/` are gitignored and absent in this clone. All Phase 8.1 testing used isolated `NL_TO_SQL_DATA_DIR` (`scratch\phase8_live_data`) and `tempfile.TemporaryDirectory()`. Note: a 0-byte `backend/databases/nl_to_sql.db` artifact created at `10:55:15` during Phase 8 remains untouched (no data).

---

## 18. Remaining Limitations & Final Verdict

1. **Ollama / `qwen2.5:1.5b` not installed on this host:** All 4 live-Qwen workflows (English, Telugu/mixed, conversational follow-up, live Chart.js from real Qwen output) remain unverified in Phase 8.1 and must be run on a host with Ollama + `qwen2.5:1.5b`.
2. **Real production `nl_to_sql.db` absent in this clone:** `test_legacy_default_database_bootstrapped_after_genuine_startup` remains skipped (mitigated by the new passing synthetic legacy DB bootstrap test).
3. **Previously documented backend API gaps unchanged:** No workspace delete endpoint, no paginated raw dataset row-preview endpoint, no flat global query-history endpoint, no persisted full result rows in SQLite conversation history.

### Final Status: **PARTIALLY ACCEPTED**
*(All visual QA across 8 views × 5 viewports with 24 genuine Edge screenshots, defect fixes, route-level code-splitting, language-override regression tests, synthetic legacy DB bootstrap test, and 327/328 backend + lint/build checks **PASSED**. Full **ACCEPTED** status awaits running the 4 live-Qwen end-to-end checks on a host where Ollama and `qwen2.5:1.5b` are installed.)*

Stopped after Phase 8.1. Phase 9 has NOT been started.
