# Phase 8.2 — Live Qwen End-to-End Acceptance Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Phase Scope:** Phase 8.2 ONLY (Phase 9 NOT started)  
**Date:** 2026-12-23  
**Git HEAD:** `cd2e092` (`by dumpa`, clean working tree prior to this report)  
**Final Decision:** **BLOCKED**

> **Executive Summary:** Live end-to-end verification with `qwen2.5:1.5b` could **not** be executed because **Ollama is not installed or running** on this host, and port `11434` is closed. Per Task 1 rules, no results were fabricated, no `FakeLLM` or mocked inference was substituted, the configured model (`qwen2.5:1.5b`) was not changed, and execution stopped after documenting environment, hash, and database-safety findings.

---

## 1. Ollama Environment Details

All checks were executed directly against the host (outside the sandbox for host paths, processes, services, and localhost ports):

| Check | Command / Target | Result |
|---|---|---|
| CLI version | `ollama --version` | **FAILED** — `ollama` not recognized (`CommandNotFoundException`) |
| Installed models | `ollama list` | **FAILED** — `ollama` not recognized (`CommandNotFoundException`) |
| `PATH` lookup | `Get-Command ollama` | Not found |
| Common install paths | `%LOCALAPPDATA%\Programs\Ollama`, `C:\Program Files\Ollama`, `C:\Program Files (x86)\Ollama`, `%USERPROFILE%\.ollama`, `C:\Ollama` | All `Exists: False` |
| Profile binary scan | Recursive search for `ollama.exe` under `C:\Users\anits-csm` (depth 4) | No matches |
| Running processes | `Get-Process -Name "*ollama*"` | None |
| Windows services | `Get-Service -Name "*ollama*"` | None |
| Port `11434` listener | `Get-NetTCPConnection -LocalPort 11434` | None (not listening) |
| Environment variables | `OLLAMA*` | None set |
| Ollama Tags API (`localhost`) | `GET http://localhost:11434/api/tags` | **FAILED** — `Unable to connect to the remote server` |
| Ollama Tags API (`127.0.0.1`) | `GET http://127.0.0.1:11434/api/tags` | **FAILED** — `Unable to connect to the remote server` |
| FastAPI → Ollama communication | `backend/main.py:172` (`qwen_client = QwenClient()`), `GET /health` (`backend/main.py:2464-2483`) calling `qwen_client.check_status()` (`backend/llm/qwen_client.py:66-92`) | **BLOCKED (unreachable)** — `check_status()` performs `requests.get("http://localhost:11434/api/tags", timeout=3.0)`, which cannot connect because no server listens on `11434`. Additionally, `sqlglot`/`fastapi`/`uvicorn` are not installed in the host Python runtime (see Section 9). |

---

## 2. Model Version and Availability

- **Configured model in repository:** `qwen2.5:1.5b` (default in `QwenClient.__init__`, `backend/llm/qwen_client.py:45`, instantiated directly as `qwen_client = QwenClient()` at `backend/main.py:172`).
- **Configured base URL:** `http://localhost:11434` (`generate_url = "http://localhost:11434/api/generate"`, `num_ctx = 4096`, `keep_alive = "15m"`, `timeout = 120`).
- **Availability:** **UNAVAILABLE.** Ollama is not installed and no model manifests exist under `%USERPROFILE%\.ollama`.
- **Policy compliance:** Configured model was **not** changed, no alternative model was pulled, and no mock/stub LLM was substituted.

---

## 3. English Workflow Result

- **Status:** **NOT EXECUTED — BLOCKED by missing Ollama / `qwen2.5:1.5b`.**
- Isolated test workspace/CSV upload and live `NL → Query Understanding → QueryIR → Query Plan → Qwen → SQL Validation → Execution → Results → Explanation` verification were not run to avoid substituting mocked inference.

---

## 4. Telugu / Mixed-Language Workflow Result

- **Status:** **NOT EXECUTED — BLOCKED by missing Ollama / `qwen2.5:1.5b`.**
- Live frontend Telugu / mixed English–Telugu query submission, detection/normalization, Qwen SQL generation, execution, and localized response verification were not run.

---

## 5. Conversational Follow-Up Result

- **Status:** **NOT EXECUTED — BLOCKED by missing Ollama / `qwen2.5:1.5b`.**
- Persistent multi-turn follow-up filter modification, QueryIR preservation, live SQL execution, and page-reload persistence verification were not run.

---

## 6. Visualization Result

- **Status:** **NOT EXECUTED — BLOCKED by missing Ollama / `qwen2.5:1.5b`.**
- Live Qwen numerical query execution, backend visualization metadata generation, Chart.js rendering, and browser screenshot capture were not run.

---

## 7. Actual SQL and Expected-versus-Returned Results

No live SQL was generated or executed during Phase 8.2 because Ollama is unavailable.

| Workflow | Natural-Language Request | Generated SQL | Validation Status | Expected Rows | Actual Returned Rows | Verdict |
|---|---|---|---|---|---|---|
| A. English query | Not submitted (blocked) | N/A | N/A | N/A | N/A | **BLOCKED** |
| B. Telugu / mixed query | Not submitted (blocked) | N/A | N/A | N/A | N/A | **BLOCKED** |
| C. Conversational follow-up | Not submitted (blocked) | N/A | N/A | N/A | N/A | **BLOCKED** |
| D. Live visualization | Not submitted (blocked) | N/A | N/A | N/A | N/A | **BLOCKED** |

---

## 8. Latency Measurements

No live Qwen inference latency measurements were captured in Phase 8.2 because Ollama is not installed or running.

---

## 9. Frontend / Backend Regression Results & Protected Source Hashes

### Environment Discovery for Regression Runners

| Component | Current Host State | Status |
|---|---|---|
| Node.js / npm | `node v24.18.0`, `npm.cmd 11.16.0` | Installed |
| `frontend/node_modules` | **Absent** (`Test-Path frontend\node_modules` → `False`) | Not installed |
| `frontend/dist` | **Absent** (`Test-Path frontend\dist` → `False`) | Not built |
| `backend/venv` | **Absent** (`Test-Path backend\venv\Scripts\python.exe` → `False`) | Not present |
| System `python` / `py` | WindowsApps stub only (`Cannot be accessed by the system`) | Unavailable |
| `C:\Users\anits-csm\anaconda3\python.exe` | Python `3.13.9` (`conda` envs: none); has `httpx 0.28.1`, `openpyxl 3.1.5`, `pandas 2.3.3`, `pydantic 2.12.4`, `requests 2.32.5`, `SQLAlchemy 2.0.43` | **Missing** `fastapi`, `uvicorn`, `python-multipart`, `xlrd`, `sqlglot` |

### Regression Suites (Current Phase 8.2 Run)

Per Task 1, execution stopped upon confirming the critical Ollama blocker and without modifying the host environment with unrequested package installs:

- **Frontend lint (`eslint .`):** **NOT RUN** in Phase 8.2 (`frontend/node_modules` absent). *(Previously passed in Phase 8.1: `0` errors, `0` warnings.)*
- **Frontend build (`vite build`):** **NOT RUN** in Phase 8.2 (`frontend/node_modules` absent). *(Previously passed in Phase 8.1: `245.51 kB` initial JS chunk, `0` warnings.)*
- **Full backend regression suite:** **NOT RUN** in Phase 8.2 (`backend/venv` absent; host Anaconda Python lacks `fastapi`, `uvicorn`, `python-multipart`, `xlrd`, `sqlglot`). *(Previously passed in Phase 8.1: `328` tests, `327` passed, `0` failed, `0` errors, `1` skipped.)*
- **Language override regression tests (`backend/tests/test_phase8_1_language_override.py`):** **NOT RUN** in Phase 8.2 for the same runtime reason. *(Source file verified present and clean on disk; confirms `preferred_language=request.preferred_language` forwarding at `backend/main.py:2857`.)*

### Phase 7.1 Protected Source Hash Verification

The baseline hash file `backups/phase8_protected_hashes_before.txt` referenced in Phase 8 / 8.1 is **absent** on this clone because `backups/` is gitignored (`.gitignore:38`). All 25 protected files present on disk were hashed (SHA-256) and verified clean relative to `HEAD` (`git status --short` returned empty prior to creating this report):

- **Direct historical SHA-256 match confirmed:** `backend/evaluation/datasets/english_telugu_nl2sql.jsonl` = `9f643164e039250f784a00e8e2502205b9177e5d674f5e8096ff0676736a0472` — **exact match** to `docs/phase-reports/PHASE_7_1_COMPLETION_REPORT.md`.
- **Recorded SHA-256 of all 24 protected `.py` files on this clone:**

| SHA-256 | Path |
|---|---|
| `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | `backend/conversation/__init__.py` |
| `e02be62e852e7db5178a18c4c4275d416d3f0325fff95e337aea2593f126fdac` | `backend/conversation/context_resolver.py` |
| `41e4d51862ad4d9e5859574d80c817b9d0cd53c161f8b86eaca5496166511e85` | `backend/conversation/conversation_manager.py` |
| `b822cf93e742f351ad987609fbc77c156bdf271a64ec988154ec366c1f7e49b7` | `backend/conversation/dialogue_state.py` |
| `e65dfecd3735a8042e4a808b395fdb3f27d2b08c4ae801cd537785d9156c8de7` | `backend/conversation/ir_updater.py` |
| `fc62f247559824f5dfca0f101c4ce36df5e541f94552bead931ff37094cd3434` | `backend/evaluation/__init__.py` |
| `967fb8076a4e927ea82b16d1b2904286ab7f81ba0c388c1d4ba3b161a74ee3b1` | `backend/evaluation/evaluator.py` |
| `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | `backend/language/__init__.py` |
| `944a9c695b4f633f97d3127885f022e32d0578d97e7ff8687867208f3e28b0e1` | `backend/language/language_detector.py` |
| `4d2467783c64b3134cd1954c6506e5a14dc7f84686a2cfe7651f7e641a741a67` | `backend/language/localization.py` |
| `ad57dea027b057830715dfc338009bf317953dffa287d0642e8bdc5c6fcade6c` | `backend/language/multilingual_normalizer.py` |
| `00a56bc9aa678f8676b5df764ca1b4c94bba818390fef2fc4b5f224681beecad` | `backend/language/query_processor.py` |
| `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | `backend/llm/__init__.py` |
| `9235df7fad8d0546465e5d1d3cd8d97d01a49d8aeae5e2003ea6acaeb2f4a019` | `backend/llm/prompt_builder.py` |
| `2631732ec7f2954014ffc0b3723da81c08e331fbc9db52ba75d38f40f7bc25b8` | `backend/llm/qwen_client.py` |
| `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | `backend/sql/__init__.py` |
| `7683956862f751a87a6ff471fe5b77d0bd420a51a76301db247d48f51f978643` | `backend/sql/execution_config.py` |
| `0a4a7f38cf711248cfb622968afe43d8ce4d76530ecc42d939da3f716f072927` | `backend/sql/sql_consistency.py` |
| `9b9a0449ab5e8889cf8ecce40cd17660b07d8d88c461dd0afe9fa447bdf7f28b` | `backend/sql/sql_corrector.py` |
| `6b440fa7062db75f125db06637bfcbfb1d76bd16ad41824507cfc7c96ff9c670` | `backend/sql/sql_generator.py` |
| `e2af44e4a7da204e21ade095869332a32dfdafd614b42eae5f8b7f8dc59f5648` | `backend/sql/sql_parameterizer.py` |
| `9c4db2f2e4b4390e95f42506cd39043dabf022d7396a6d509753ee214d322f03` | `backend/sql/sql_validation_gate.py` |
| `30bbad846d3733164b45138c2499ee953c6f3ac203f6626d47eab9e314dca266` | `backend/sql/sql_validator.py` |
| `82eb20d7c11e2d60c34d450c2d9164e080c503be41b67b694fde499ed905f33e` | `backend/intelligence/query_ir.py` |

---

## 10. Production Database and Backup Integrity Findings

All database checks were strictly read-only. **No database file was created, modified, overwritten, or deleted.**

### On-Disk State in This Workspace

| Artifact | Previously Verified Reference (Phase 2.1 / 7.1 Reports) | Current Workspace State |
|---|---|---|
| `backend/databases/nl_to_sql.db` (production) | `49,152` bytes, SHA-256 `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`, tables `hospital` (7 rows) & `hospital_data_1` (7 rows) | **Absent** — `backend/databases/` directory does not exist on this clone |
| `backend/databases/nl_to_sql.db` (Phase 8 0-byte artifact) | Reported in Phase 8.1 docs as `0` bytes (`2026-12-23 10:55:15`) | **Absent** on this clone (gitignored; not committed) |
| `backups/data_phase2_prechange_nl_to_sql_20261217.sqlite` | `49,152` bytes, SHA-256 `34e0333095fb6e4adb21d0b5f1b8630a621e4d1e849f36778a1dd552759d97f4` (identical DDL & row hashes; only 6 SQLite header bytes differed from `sqlite3.Connection.backup()`) | **Absent** — `backups/` directory does not exist on this clone |
| `backend/uploaded_datasets/` | `40` files (`380,629` bytes) | **Absent** (gitignored) |
| Git history for `*.db`, `backups/*`, `backend/databases/*` | Should not contain runtime databases | **Empty** — `git log --all --stat` and `git ls-files` confirm none were ever committed |

### Root-Cause Analysis of the Zero-Byte `backend/databases/nl_to_sql.db` Artifact

Static code tracing explains exactly how the previously reported `0`-byte `backend/databases/nl_to_sql.db` file gets created when the production DB is absent:

1. `backend/main.py:123` invokes `dataset_registry.ensure_default_workspace()` inside FastAPI's `_lifespan` startup hook.
2. `backend/storage/registry.py:301-302` resolves `default_db_path = Path(database_manager.DATABASE_PATH).resolve()` (defaulting to `backend/databases/nl_to_sql.db`) and calls `database_manager.ensure_sqlite_database_file(default_db_path)`.
3. `backend/database/database_manager.py:54-60` calls `target_path.parent.mkdir(parents=True, exist_ok=True)` and opens/closes a SQLAlchemy SQLite connection (`with engine.connect(): pass`) with no DDL statement — SQLite initializes an empty **`0`-byte** file on disk when opening a nonexistent path.

Therefore, the `0`-byte artifact documented on the prior Phase 8.1 machine was caused by initializing the default workspace path without an existing `nl_to_sql.db` (or without `NL_TO_SQL_DATA_DIR` redirected during startup/test), **not** by corruption or overwriting of the production database. Hash comparison against the live working copy or backup cannot be performed on this clone because both `backend/databases/` and `backups/` are gitignored (`.gitignore:33-38`) and absent here.

---

## 11. Remaining Blockers

1. **Primary Blocker — Ollama Not Installed / Not Running:**
   - Missing binary: `ollama` (`PATH`, standard Program Files / LocalAppData / `.ollama` directories all absent).
   - Missing local service: nothing listening on `http://localhost:11434`.
   - Missing model: `qwen2.5:1.5b` cannot be verified or invoked.
   - **Action needed to unblock Phase 8.2:** Install Ollama on the host, ensure the service is running on `http://localhost:11434`, and run `ollama pull qwen2.5:1.5b` (then verify `ollama list` and `http://localhost:11434/api/tags`).
2. **Secondary Environment Gaps on This Clone:**
   - `backend/venv` is absent, and Anaconda base Python `3.13.9` lacks `fastapi`, `uvicorn`, `python-multipart`, `xlrd`, and `sqlglot`.
   - `frontend/node_modules` is absent (`vite` / `eslint` not yet installed on this clone).
   - Original gitignored `backend/databases/nl_to_sql.db`, `backups/`, and `backend/uploaded_datasets/` are absent on this clone, preventing direct on-disk SHA-256 comparison against `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89` or `backups/phase8_protected_hashes_before.txt`.
3. **Other Previously Open Items (Unchanged):**
   - Native Telugu speaker review of `backend/evaluation/datasets/english_telugu_nl2sql.jsonl` (400 records currently `validation_status: "unvalidated"`).

---

## Final Decision

**BLOCKED** — Ollama or another critical dependency prevents live testing.

Stopped after Phase 8.2. Phase 9 has NOT been started.
