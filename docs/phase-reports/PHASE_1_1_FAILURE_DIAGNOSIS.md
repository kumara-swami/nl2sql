# Phase 1.1 Failure Diagnosis & Prompt Size Analysis

## 1. Purpose

This document records the evidence-based investigation into the HTTP 500 error observed during the Phase 1 live Ollama end-to-end `/query` smoke test and provides exact measurements of prompt size, component contributions, and token consumption.

---

## 2. Complete `/query` Request Execution Flow

1. **Incoming Request (`backend/main.py:1895`, `execute_natural_language_query`):**
   - Payload: `{"query": "Show NAME and AGE from Visakhapatnam where age > 16"}` parsed via `QueryRequest`.
2. **Schema Retrieval (`backend/main.py:1940-1942`):**
   - Uses global `current_schema` populated by `extract_schema()` during `/upload` and formatted into text by `SchemaManager(current_schema).format_for_llm()`.
3. **Language Processing & Semantic Hints (`backend/main.py:1948-1963`):**
   - `QueryProcessor(user_question, current_schema).process()` extracts:
     - `numeric_condition`: `AGE > 16`
     - `categorical_value`: `CITY = 'VISAKHAPATNAM'`
4. **Conversation & Context Resolution (`backend/main.py:1969-1999`):**
   - `ConversationManager.get_context_info()` (`is_follow_up = False`) and `ContextResolver.resolve()` (`resolution_type = "independent"`).
5. **Question Analysis & Query Planning (`backend/main.py:2005-2065`):**
   - `QuestionAnalyzer(current_schema).analyze()` + `QueryPlanner(current_schema).build_plan()` (`needs_clarification = False`, `operation = "filter"`).
6. **Prompt Construction (`backend/main.py:2071-2080`):**
   - `PromptBuilder.build_prompt()` assembles schema text, resolved query, serialized JSON `query_plan`, resolved conditions, semantic hints, conversation history, and 10 numbered rule blocks + 17-point self-check.
7. **SQL Generation & Ollama Call (`backend/main.py:2086-2104`, `backend/sql/sql_generator.py`, `backend/llm/qwen_client.py:70-150`):**
   - `SQLGenerator.generate()` passes `prompt` to `qwen_client.generate_sql(prompt, max_new_tokens=256)`.
   - `QwenClient` sends `POST http://localhost:11434/api/generate` with `model="qwen2.5:1.5b"`, `temperature=0`, `num_predict=256`, `num_ctx=4096`, `keep_alive="15m"`, `timeout=(10, 300)`.
8. **Response Parsing, Validation, Execution (`backend/main.py:2105-2525`):**
   - `QwenClient.clean_sql()` → `_normalize_generated_sql()` → `SQLValidationGate` + `SQLCorrector` → `QueryExecutor` → `ResultVerifier` → `AnswerGenerator` → `ResultProcessor` → `SQLExplainer` → `VisualizationEngine`.
9. **Exception Catch-All (`backend/main.py:2526-2530`):**
   - Any non-`HTTPException` raised during steps 2–8 (including `RuntimeError` from `QwenClient.generate_sql`) is caught by `except Exception as error:` and converted into a generic `HTTPException(status_code=500, detail=str(error))`.

---

## 3. Actual Root Cause of the Phase 1 HTTP 500 Error

Inspection of `C:\Users\S KUMARASWAMI\AppData\Local\Ollama\server.log` from the failed Phase 1 run (`2026-12-17 17:00:29`–`17:20:06`) proves **the HTTP 500 did NOT originate in SQL parsing, SQL validation, SQLite execution, or result processing**.

### Confirmed Ollama Server Log Evidence
```text
time=2026-12-17T17:00:29.338+05:30 level=INFO source=sched.go:1204 msg="disabling mmap for llama-server load by default" ... reason=cpu
time=2026-12-17T17:00:30.752+05:30 level=INFO source=sched.go:676 msg="system memory" total="15.2 GiB" free="2.4 GiB" free_swap="1.8 GiB"
time=2026-12-17T17:00:30.776+05:30 level=INFO source=llama_server.go:1459 msg="waiting for llama-server to become available" status="llm server error"
time=2026-12-17T17:20:06.224+05:30 level=INFO source=sched.go:704 msg="Load failed" ... error="timed out waiting for llama-server to start - "
[GIN] 2026/12/17 - 17:20:06 | 500 | 19m40s | 127.0.0.1 | POST "/api/generate"
```

### Root-Cause Chain (Confirmed vs. Secondary)
1. **Confirmed Immediate Cause:** Ollama's internal `llama-server.exe` runner failed to initialize under low available system memory (`free="2.4 GiB"`, `reason=cpu`, `status="llm server error"`) and timed out starting (`"timed out waiting for llama-server to start"`), returning **HTTP `500` from Ollama** (`POST /api/generate`).
2. **Confirmed Backend Error-Handling Gap:** `QwenClient.generate_sql()` called `response.raise_for_status()`, wrapped the `500` `HTTPError` in a generic `RuntimeError("Ollama request failed: ...")`, and `backend/main.py` caught `Exception` and surfaced an undifferentiated **FastAPI HTTP `500`** without distinguishing model-unavailable / Ollama-runner / timeout / prompt-capacity errors.
3. **Confirmed Contributing Performance & Context Risk:** When Ollama subsequently started cleanly (`task-224` reproduction), the exact same single-table 4-column query **succeeded with HTTP 200**, but **PromptBuilder emitted `17,170` characters (`3,264` actual Ollama input tokens)** and consumed **`99.70s`** on CPU (`8.12s` model load + `~91.58s` prompt eval + generation). Because `num_ctx=4096` and `max_new_tokens=256`, even a modest 4-column table used **79.7%** of the entire context window, leaving almost zero budget for larger schemas, multi-table joins, or multi-turn conversation history.

---

## 4. Prompt Size & Token Measurements (Task B)

### Measurement Methodology & Limitations
- **Exact Model Token Count (Live Ollama `prompt_eval_count`):** Obtained directly from Ollama's `/api/generate` response for `qwen2.5:1.5b` on `hospital.csv` (`17,170` chars = **`3,264` tokens**, average **`~5.26` chars/token** for English prose + JSON + schema).
- **Estimation Method for Offline/Budgeting:** Because dense JSON/SQL identifiers tokenize at ~`3.0–4.0` chars/token while English prose tokenizes at ~`4.5–5.5` chars/token, a conservative estimator (`ceil(chars / 3.5)`, or `max(ceil(chars / 3.5), word_based_estimate)`) is safer than assuming 5 chars/token so prompts never overflow `num_ctx=4096`.

### Component Breakdown (`hospital.csv` — 1 table, 4 columns)

| Prompt Component | Characters | Share of Prompt | Measured / Estimated Tokens |
|---|---:|---:|---:|
| Static rules, examples & 17-item self-check (`PromptBuilder.build_prompt`) | `14,354` | `83.6%` | ~`2,729` (est. proportional) |
| `formatted_schema` (`SchemaManager.format_for_llm`) | `1,197` | `7.0%` | ~`228` |
| `query_plan` raw JSON (`_build_query_plan_section`) | `1,105` | `6.4%` | ~`210` |
| `semantic_hints` (`_build_semantic_section`) | `376` | `2.2%` | ~`71` |
| `resolved_query` (question) | `51` | `0.3%` | ~`10` |
| `conversation_history` (empty) | `48` | `0.3%` | ~`9` |
| `resolved_context` | `39` | `0.2%` | ~`7` |
| **Total Prompt** | **`17,170`** | **`100%`** | **`3,264` (actual Ollama `prompt_eval_count`)** |

### Context Configuration & Budget Analysis
- **Configured `num_ctx`:** `4096` tokens (`QwenClient.generate_sql`)
- **Configured `max_new_tokens` (`num_predict`):** `256` tokens (`SQLGenerator`, `SQLCorrector`)
- **Available Prompt Budget:** `4096 - 256 (output) - 384 (safety margin) = 3,456` tokens max (ideally `< 1,200` tokens for fast CPU inference).
- **Wider Schema Comparison (`student-data.csv` — 31 columns):** `formatted_schema` grows to `2,783` chars and total prompt grows to `18,378` chars (`~3,500+` tokens before adding conversation history or multi-table joins), leaving almost no margin below `num_ctx = 4096`.
- **Key Takeaway:** **`83.6%` (`14,354` chars)** of every prompt is static repetitive boilerplate, and `SchemaManager` blindly dumps all tables, all columns, and up to `20` sample values per column even when irrelevant. Compressing static instructions without removing safety rules and selecting relevant schema/samples dynamically will drastically cut CPU latency (`~99.7s` -> much lower) and prevent context overflow.
