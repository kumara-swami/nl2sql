# Phase 8.1 — Environment Investigation Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Purpose:** Verify browser automation (Microsoft Edge), Ollama / `qwen2.5:1.5b`, ports, isolated test data, and protected files prior to Phase 8.1 visual QA and acceptance testing.

---

## 1. Browser & Automation Environment

| Component | Finding | Path / Version |
|---|---|---|
| **Microsoft Edge** | **Installed** | `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` (`159.0.4402.72`) |
| **Google Chrome** | Not installed | `C:\Program Files\Google\Chrome\Application\chrome.exe` absent |
| **`chrome_devtools` MCP** | Unavailable | Expects Chrome `DevToolsActivePort` (absent) |
| **System / Backend Playwright** | Not pre-installed | `playwright` absent in `backend/venv` and system Python |
| **Playwright Strategy** | Scratch dev-only venv | Installed `playwright` in conversation scratch venv (`scratch\pw_venv`) configured with `channel="msedge"` to control the already-installed Microsoft Edge browser — **zero** Chromium download and **zero** runtime/package changes to `frontend/package.json` or `backend/requirements.txt` |

---

## 2. Ollama & Model Environment

| Check | Result |
|---|---|
| `Get-Command ollama` | Not found (`PATH` has no `ollama` executable) |
| `%LOCALAPPDATA%\Programs\Ollama` | Absent |
| `C:\Program Files\Ollama` | Absent |
| `%USERPROFILE%\.ollama` | Absent |
| `http://localhost:11434/api/tags` | Connection timed out (port `11434` not listening) |
| `qwen2.5:1.5b` availability | **Unavailable on this machine** (Ollama not installed/running; no model was pulled or replaced per Phase 8.1 rules) |

---

## 3. Runtime, Ports & Isolated Test Environment

| Item | Status | Notes |
|---|---|---|
| **Node.js / npm** | `v24.11.0` / `11.6.1` | Use `npm.cmd` / `npx.cmd` (`npm.ps1` blocked by execution policy) |
| **Python (`backend/venv`)** | `Python 3.13.1` | Contains exact `backend/requirements.txt` + `httpx==0.28.1` |
| **Ports `8000`, `5173`, `11434`** | Free before test startup | Safe to launch isolated FastAPI (`:8000`) and Vite preview (`:5173`) |
| **Existing isolated test data** | Present | `scratch\phase8_live_data` (`academic_demo`, `empty_sandbox`, `students.csv`, `enrollments.csv`) |
| **Protected source hash baseline** | Present | `backups/phase8_protected_hashes_before.txt` (25 files) |
| **`backend/databases/nl_to_sql.db`** | **0-byte file present** (timestamp `2026-12-23 10:55:15`) | Created during a prior unittest run in Phase 8 (empty 0 bytes; contains no production tables). Original production `nl_to_sql.db` with `hospital` / `hospital_data_1` tables and `backend/uploaded_datasets/` are gitignored and absent on this clone. |

---

## 4. Phase 8.1 Plan Based on Environment

1. **Automated Visual QA (Task 2):** Run Playwright against **installed Microsoft Edge** (`channel="msedge"`) across all 8 views and all 5 exact viewports (`1440×900`, `1024×768`, `768×1024`, `390×844`, `360×800`), checking horizontal overflow, console errors, modal/drawer behavior, charts/tables, and saving genuine PNG screenshots under `docs/phase-reports/phase8_1_screenshots/`.
2. **Live Qwen Checks (Task 3):** **Blocked by missing Ollama installation on this host** — document honestly as NOT executed with exact evidence (do NOT mock/fake as live Qwen).
3. **Language Override Regression Test (Task 4):** Add dedicated `unittest` coverage verifying `preferred_language` forwarding across all 4 required scenarios in `backend/tests/test_phase8_1_language_override.py`.
4. **Skipped Legacy DB Bootstrap Test (Task 5):** Update `test_phase2_2_genuine_restart.py` so the real-legacy test skips clearly on absent/0-byte `nl_to_sql.db` **and** add a self-contained temporary legacy DB bootstrap test with synthetic tables (never creating or overwriting production `backend/databases/nl_to_sql.db`).
5. **Performance & Bundle Observation (Task 6):** Measure real page/bundle metrics and consider safe route-level `React.lazy` code-splitting only if clean and risk-free.
