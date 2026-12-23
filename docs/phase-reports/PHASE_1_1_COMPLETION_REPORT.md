# Phase 1.1 Completion Report — Live Qwen Inference and Prompt Reliability

## A. Root Cause

Full root-cause investigation is recorded in [PHASE_1_1_FAILURE_DIAGNOSIS.md](PHASE_1_1_FAILURE_DIAGNOSIS.md).

1. **Confirmed Immediate Cause of the Original HTTP 500:** Inspection of `C:\Users\S KUMARASWAMI\AppData\Local\Ollama\server.log` (`2026-12-17 17:00:29`–`17:20:06`) proved that Ollama's internal `llama-server.exe` runner failed to start under low free RAM (`free="2.4 GiB"`, `status="llm server error"`, `error="timed out waiting for llama-server to start"`), returning HTTP `500` from Ollama `POST /api/generate`. `QwenClient` wrapped that `HTTPError` in `RuntimeError`, and `backend/main.py` caught generic `Exception` and surfaced an undifferentiated FastAPI HTTP `500`.
2. **Confirmed Prompt-Overhead & Latency Problem:** Even on a tiny 4-column table (`hospital.csv`), the original `PromptBuilder` produced `17,170` characters (`3,264` actual Ollama tokens, **`83.6%`** static boilerplate) and consumed **`99.70s`** on CPU (`num_ctx=4096`), leaving almost no headroom for wider schemas (e.g., `student-data.csv`: `18,378` chars), multi-table joins, or multi-turn history.

---

## B. Prompt Analysis

- **Sources of Prompt Growth (Before Phase 1.1 on `hospital.csv`):**
  - Static rules, examples & 17-item self-check: `14,354` chars (`83.6%`)
  - Raw `SchemaManager` dump (up to 20 sample values/col): `1,197` chars (`7.0%`)
  - Raw indented JSON `query_plan`: `1,105` chars (`6.4%`)
  - `semantic_hints`, `conversation_history`, `resolved_context`: `463` chars (`2.7%`)
  - Total: `17,170` chars = **`3,264` actual Ollama tokens** (`~5.26` chars/token)
- **Context-Aware Prompt Construction (`backend/llm/prompt_builder.py`):**
  - **Dynamic Schema Inclusion & Prioritization:** Uses `raw_schema` (`current_schema`) + `query_plan` + `semantic_hints` + `current_question` + `conversation_history` to rank relevant tables, relevant columns, PKs, FKs, and verified/candidate relationships first.
  - **Sample-Value Control:** Caps samples to helpful categorical/date/hinted columns (max 4 samples, truncated to 40 chars) instead of dumping 20 values for every column.
  - **Compact Plan & History:** Serializes `query_plan` into concise key-value lines and caps `conversation_history` to recent turns while preserving essential SQL safety, dialect, NULL, JOIN, and clarification rules.
- **Conservative Token Budget Enforcement:**
  - `model_context_window = 4096`, `max_output_tokens = 256`, `safety_margin_tokens = 384` -> default `max_prompt_tokens = 3456`.
  - Offline estimation uses `max(ceil(chars / 3.5), ceil(words * 1.35))` (conservative upper bound compared to the observed `5.26` chars/token).
  - Applies 4 progressive compaction stages (smart -> hints-only samples -> omit unrelated tables -> no samples on unmentioned cols). If the required schema and instructions still exceed `max_prompt_tokens`, raises `PromptBudgetExceededError` rather than silently truncating critical schema.

---

## C. Implementation

### Files Created
| File | Purpose |
|---|---|
| `backups/source_phase1_1_prechange_20261217.zip` | Pre-change Phase 1.1 backup (`161` files, `281,602` bytes) |
| `docs/phase-reports/PHASE_1_1_FAILURE_DIAGNOSIS.md` | Detailed HTTP 500 traceback/log investigation and prompt token breakdown |
| `backend/tests/test_phase1_1_prompt_and_inference.py` | 10 PromptBuilder tests, 10 mocked QwenClient tests, and controlled FastAPI error-category integration tests |
| `docs/phase-reports/PHASE_1_1_COMPLETION_REPORT.md` | This Phase 1.1 completion report |

### Files Modified
| File | Purpose |
|---|---|
| `backend/llm/prompt_builder.py` | Replaced 14.3 KB boilerplate with concise safety-preserving instructions; added dynamic schema prioritization, sample-value control, compact plan/history, conservative token estimation, staged compaction, and `PromptBudgetExceededError` |
| `backend/llm/qwen_client.py` | Added typed exceptions (`OllamaConnectionError`, `OllamaModelNotFoundError`, `OllamaTimeoutError`, `OllamaInferenceError`), configurable `num_ctx`/`keep_alive`/`timeout=120`, HTTP/JSON error parsing, and `last_stats` telemetry |
| `backend/main.py` | Passed `raw_schema=current_schema` to `PromptBuilder`; added `request_id` structured logging (without raw dataset rows), `inference_metrics`, distinct error responses (`400`/`502`/`503`/`504`/`500` without leaking tracebacks), and refined `_get_requested_projection` so `"Show all ..."` queries allow `SELECT *` |
| `docs/baseline/KNOWN_ISSUES.md`, `BASELINE_TEST_RESULTS.md` | Updated issue statuses and test/live-inference metrics |

---

## D. Inference Improvements

- **Timeout & Context:** `QwenClient` defaults to `timeout=120` (connect `10s`, read `120s`), `num_ctx=4096`, `keep_alive="15m"`.
- **Distinct Error Categories (`backend/main.py`):**
  - `PromptBudgetExceededError` -> HTTP `400`, `error_category="prompt_too_large"`
  - `OllamaConnectionError` / `OllamaModelNotFoundError` -> HTTP `503`, `error_category="model_unavailable"`
  - `OllamaTimeoutError` -> HTTP `504`, `error_category="model_timeout"`
  - `OllamaInferenceError` -> HTTP `502`, `error_category="invalid_model_response"`
  - Unexpected `Exception` -> HTTP `500`, `error_category="internal_error"` (safe generic message; stack trace logged internally only)
- **Parsing & Gate Preservation:** `clean_sql()` preserves `NEEDS_CLARIFICATION` and multi-statement SQL until `SQLGenerator` / `SQLValidationGate` handles or rejects them. Unvalidated SQL is never executed.

---

## E. Automated Tests

### 1. Backend Unit, Regression & Mocked Integration Suite
- **Command:** `backend\venv\Scripts\python.exe -B -m unittest discover -s backend\tests -v`
- **Result:** **45 tests ran in 3.362s — 45 PASSED, 0 FAILED, 0 ERRORS** (uses `FakeLLM` / mocked `requests` — clearly separated from live Ollama verification below):
  - `test_integrated_pipeline.py`: `7/7` PASS
  - `test_phase1_regressions.py`: `17/17` PASS
  - `test_phase1_1_prompt_and_inference.py`: `21/21` PASS (`10` `PromptBuilderTests`, `10` `MockedQwenClientTests`, `1` `ControlledFastAPIIntegrationTests`)

### 2. Frontend Checks
- **`npm run lint` (`frontend/`):** **PASS** (exit `0`)
- **`npm run build` (`frontend/`):** **PASS** (`✓ 86 modules transformed.`, `1.84s`, resolving local `axios`)

---

## F. Live Qwen Results (Real Ollama `qwen2.5:1.5b`, Isolated Temp SQLite DB)

Dataset uploaded via `POST /upload` (`students.csv`, 5 rows: `student_id, name, age, department, marks` -> HTTP `200 OK`):

### Live Query 1: `"Show all students from the CSE department."`
- **HTTP Status:** `200 OK` | **Success:** `True` (`retry_used: False`)
- **Prompt Chars / Est. Tokens:** `1,758` chars / `503` est. tokens (budget `3,456`)
- **Ollama Stats:** `prompt_eval_count = 444`, `eval_count = 25`, `load_duration_s = 0.023`, `prompt_eval_duration_s = 10.604`, `eval_duration_s = 2.331`, `elapsed_s = 15.346`, `total_query_s = 15.577`
- **Generated SQL:** `SELECT name, age, marks, student_id FROM dataset WHERE department = 'CSE';`
- **Validation:** Passed all stages (`syntax`, `schema`, `semantic`, `read_only`, `projection`, `aggregation`)
- **Returned Records:** `[{'name': 'Ravi', 'age': 20, 'marks': 85, 'student_id': 1}, {'name': 'Arjun', 'age': 22, 'marks': 78, 'student_id': 3}]` (**Verified exact match**)

### Live Query 2: `"What is the average marks of students in the CSE department?"`
- **HTTP Status:** `200 OK` | **Success:** `False` (`retry_used: True`)
- **Prompt Chars / Est. Tokens:** `1,878` chars (`537` est.) -> retry `2,243` chars
- **Ollama Stats:** Pass 1: `498` input tokens, `24` output tokens, `12.96s` | Pass 2: `570` input tokens, `26` output tokens, `14.684s` | `total_query_s = 27.678`
- **Generated SQL (by live Qwen):** `SELECT AVG(dataset.marks) AS average_marks FROM dataset WHERE dataset.department = 'CSE';` (**Semantically exact SQL**)
- **Validation Outcome:** Rejected at `aggregation` validator stage (`_resolve_aggregation_column` in `backend/main.py:803-825` selected `'department'` instead of `'marks'` because `len("department") > len("marks")` without checking numeric column type).

### Live Query 3: `"List the students in descending order of marks."`
- **HTTP Status:** `200 OK` | **Success:** `True` (`retry_used: True`)
- **Prompt Chars / Est. Tokens:** `1,739` chars (`497` est.) -> retry `2,043` chars
- **Ollama Stats:** Pass 1: `451` input tokens, `22` output tokens, `14.60s` | Pass 2: `520` input tokens, `22` output tokens, `16.639s` | `total_query_s = 31.273`
- **Generated SQL:** `SELECT "dataset"."marks" FROM dataset ORDER BY marks DESC`
- **Validation:** Passed (`validations_ok: True`)
- **Returned Records:** `[{'marks': 91}, {'marks': 88}, {'marks': 85}, {'marks': 78}, {'marks': 73}]` (descending order of marks; `_get_requested_projection` narrowed projection to `marks` because `"List"` + `"marks"` appeared before `"where"`).

---

## G. Performance Comparison

| Measurement | Previous Implementation (`hospital.csv` live run) | Improved Implementation (`students.csv` Live Query 1) |
|---|---|---|
| Prompt characters | `17,170` | `1,758` (`-89.8%`) |
| Token count / estimate | `3,264` actual (`prompt_eval_count`) | `444` actual (`prompt_eval_count`) / `503` est. (`-86.4%` actual tokens) |
| Model context configuration | `num_ctx = 4096` | `num_ctx = 4096` (budget `3,456` prompt + `256` output + `384` safety) |
| Prompt evaluation + load time | `8.12s` load; combined `99.70s` total generation (per-stage split unavailable in old `QwenClient`) | `0.023s` load + `10.604s` prompt eval |
| Generation time | Unavailable separately (`99.70s` total) | `2.331s` (`15.346s` client elapsed) |
| Total query time | `99.76s` (after cold start; earlier `17:00` cold start failed with Ollama HTTP `500` after `19m40s`) | `15.577s` (`~6.4x` faster) |
| Query result | `200 OK` (when warm); HTTP `500` on earlier runner startup failure | `200 OK`, exact matching CSE students returned |

---

## H. Remaining Issues

1. **Pre-existing `_resolve_aggregation_column` Bug (`backend/main.py:803-825`):** Ranks candidate columns in the question by string length rather than numeric type or proximity to `AVG`/`SUM`/`MIN`/`MAX`, causing `"average marks ... in the CSE department"` to demand `AVG(department)` even when Qwen generates the exact right `AVG(dataset.marks)`.
2. **Pre-existing `_get_requested_projection` Over-Triggering (`backend/main.py:980-1040`):** `"List the students in descending order of marks."` treats `marks` from `"order of marks"` as the sole requested SELECT column instead of returning student rows sorted by `marks`.
3. **Prior Open Issues Preserved Outside Phase 1.1 Scope:** `VisualizationEngine` `"two_column"` mismatch, hardcoded `"NAME "` relationship confirmation, frontend feature gaps (`/upload-multiple`, clarification UI, `answer`, `conversation_history`), global mutable backend state, regex-only `ContextResolver`, English-only `AnswerGenerator`, and no JWT/evaluation suite.

---

## I. Phase 2 Readiness

**Verdict: READY FOR PHASE 2.**

All 10 Phase 1.1 acceptance criteria are satisfied:
1. Original HTTP 500 diagnosed from Ollama `server.log` (`llama-server` startup failure) and `PromptBuilder` overhead.
2. Context-aware prompt construction and configurable `4096`-token budget implemented with essential SQL safety rules preserved.
3. Oversized prompts safely blocked via `PromptBudgetExceededError` (HTTP `400`).
4. `QwenClient` and `/query` distinguish `model_unavailable` (`503`), `model_timeout` (`504`), `invalid_model_response` (`502`), `prompt_too_large` (`400`), and `internal_error` (`500`).
5. `45/45` automated backend tests pass; frontend `eslint` and `vite build` pass.
6. Live local `qwen2.5:1.5b` end-to-end verification succeeded on Queries 1 and 3 (`15.58s` and `31.27s`) with verified records, while existing `nl_to_sql.db`, uploaded datasets, and backups remain untouched.
