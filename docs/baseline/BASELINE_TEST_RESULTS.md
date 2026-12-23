# Baseline & Phase 1 Test Results

---

## Part 1 — Phase 0 Baseline (Before Fixes)

### Backend (`unittest` on `backend/tests/test_integrated_pipeline.py`)
- **Command:** `backend\venv\Scripts\python.exe -B -m unittest discover -s backend\tests -v`
- **Result:** **7 tests in 12.885s — 4 PASSED, 2 FAILED, 2 ERRORS** (`FakeLLM` mocked)
  - `PhaseUnitTests` (4/4): PASS
  - `test_upload_schema_and_end_to_end_query_with_repair_and_followup`: FAIL (`SQLValidator._column_matches` rejected unqualified `CITY`/`AGE`)
  - `test_upload_multiple_related_tables_join`: FAIL (`needs_clarification=True`) + ERROR (`PermissionError [WinError 32]` in `tearDown`)
  - `test_upload_multiple_unrelated_tables_stops_for_clarification`: PASS (assertions) + ERROR (`PermissionError [WinError 32]` in `tearDown`)

### Frontend (Before Phase 1)
- `npm run lint`: PASS (exit 0)
- `npm run build`: PASS locally only via external `C:\Users\S KUMARASWAMI\node_modules\axios` (`axios` missing from `frontend/package.json` and `frontend/node_modules`)

---

## Part 2 — Phase 1 Verification (After Fixes)

### 1. Backend Unit, Regression & Integration Tests (`unittest`, `FakeLLM` mocked)
- **Command:** `backend\venv\Scripts\python.exe -B -m unittest discover -s backend\tests -v`
- **Result:** **24 tests ran in 1.753s — 24 PASSED, 0 FAILED, 0 ERRORS** (0 `ResourceWarning`s)
  - `test_integrated_pipeline.py` (7/7 PASS):
    - 4 `PhaseUnitTests`: PASS
    - `test_upload_schema_and_end_to_end_query_with_repair_and_followup`: PASS
    - `test_upload_multiple_unrelated_tables_stops_for_clarification`: PASS
    - `test_upload_multiple_related_tables_join`: PASS (verifies clarification stop + confirmation + JOIN execution)
  - `test_phase1_regressions.py` (17/17 PASS):
    - `SQLValidatorRegressionTests` (7 tests covering all 8 required single/multi-table/alias/error cases): PASS
    - `DatabaseLifecycleTests` (2 tests: repeated execution + failure cleanup + Windows temp DB disposal): PASS
    - `SemanticHintAssignmentTests` (3 tests: bare numbers ignored, explicit cross-domain filters, unique age cue vs ambiguity): PASS
    - `QwenResponseParsingTests` (5 tests: markdown stripping, clarification marker preservation, multi-statement preservation & rejection, non-SQL/empty safety, `/health` check): PASS

### 2. Archived `pytest` Suites
- **Status:** **BLOCKED / NOT EXECUTED** (`pytest` not installed in `backend/venv`, left un-installed outside Phase 1 scope).

### 3. Frontend Verification
- **Dependency Resolution (`node -e "console.log(require.resolve('axios'))"`):**
  - Resolves locally to `C:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project\frontend\node_modules\axios\dist\node\axios.cjs` (`axios@^1.22.0`).
- **`npm run lint`:** **PASS** (exit code 0).
- **`npm run build`:** **PASS** (`✓ 86 modules transformed.`, built in `1.26s`, output in `frontend/dist/`).

### 4. Runtime & Live-Model Checks
- **Backend Imports & `xlrd`:** `xlrd==2.0.2` and `main` imported cleanly.
- **FastAPI Endpoints (`TestClient`):**
  - `GET /` -> `200`: `{"message": "Natural Language to SQL system is running.", "status": "active"}`
  - `GET /health` -> `200`: `{"status": "ok", "database_loaded": false, "schema_loaded": false, "ollama": {"connected": true, "model_available": true, "model": "qwen2.5:1.5b", "error": null}}`
- **Existing SQLite DB (`backend/databases/nl_to_sql.db`, read-only):** Preserved intact (`[('hospital', 7), ('hospital_data_1', 7)]`).
- **Live Ollama (`qwen2.5:1.5b`) End-to-End Smoke Test (isolated temp dir):**
  - `POST /upload` (`hospital.csv`): `200 OK`
  - `POST /query` (`"Show NAME and AGE from Visakhapatnam where age > 16"`): `PromptBuilder` generated **17,170 characters**; live `/query` returned **HTTP 500** (`success: None`).

---

## Part 3 — Phase 1.1 Verification (Prompt Reliability & Live Qwen Inference)

### 1. Automated Backend Suite (`unittest`, `FakeLLM` / mocked `requests`)
- **Command:** `backend\venv\Scripts\python.exe -B -m unittest discover -s backend\tests -v`
- **Result:** **45 tests ran in 3.362s — 45 PASSED, 0 FAILED, 0 ERRORS**
  - `test_integrated_pipeline.py` (`7/7`), `test_phase1_regressions.py` (`17/17`), `test_phase1_1_prompt_and_inference.py` (`21/21`).

### 2. Frontend Checks
- **`npm run lint`:** **PASS** (exit `0`).
- **`npm run build`:** **PASS** (`✓ 86 modules transformed.`, `1.84s`).

### 3. Live End-to-End Qwen (`qwen2.5:1.5b`) Verification (Isolated Temp SQLite DB, `students.csv`)
- **Query 1 (`"Show all students from the CSE department."`):** `200 OK`, `success: True`, `retry_used: False`, `1,758` chars (`444` Ollama input tokens, `25` output tokens), `15.346s` inference (`15.577s` total), SQL `SELECT name, age, marks, student_id FROM dataset WHERE department = 'CSE';`, returned exact 2 CSE rows (`Ravi`, `Arjun`).
- **Query 2 (`"What is the average marks of students in the CSE department?"`):** `200 OK`, `success: False` (`27.678s` total with 1 retry). Live Qwen generated exact SQL `SELECT AVG(dataset.marks) AS average_marks FROM dataset WHERE dataset.department = 'CSE';`, but pre-existing `_resolve_aggregation_column` rejected it by picking `'department'` (longer string than `'marks'`).
- **Query 3 (`"List the students in descending order of marks."`):** `200 OK`, `success: True` (`31.273s` total with 1 retry), returned all 5 marks `[91, 88, 85, 78, 73]` in descending order.
- **Existing `backend/databases/nl_to_sql.db`:** Preserved untouched (`[('hospital', 7), ('hospital_data_1', 7)]`).

---

## Part 4 — Phase 1.1.2 Verification (Aggregation & Projection Resolution)

### 1. Automated Backend Suite (`unittest`, `FakeLLM` / mocked `requests`)
- **Command:** `backend\venv\Scripts\python.exe -B -m unittest discover -s backend\tests -v`
- **Result:** **62 tests ran in 3.925s — 62 PASSED, 0 FAILED, 0 ERRORS**
  - `test_integrated_pipeline.py` (`7/7`), `test_phase1_regressions.py` (`17/17`), `test_phase1_1_prompt_and_inference.py` (`21/21`), `test_phase1_1_2_agg_and_proj.py` (`17/17`).

### 2. Frontend Checks
- **`npm run lint`:** **PASS** (exit `0`).
- **`npm run build`:** **PASS** (`✓ 86 modules transformed.`, `1.14s`).

### 3. Live End-to-End Qwen (`qwen2.5:1.5b`) Verification (Isolated Temp SQLite DB, `students.csv`)
- **Query 1 (`"What is the average marks of students in the CSE department?"`):** `200 OK`, `success: True`, `retry_used: False`, `498` input tokens, `24` output tokens, `5.966s` inference (`6.324s` total), SQL `SELECT AVG(marks) AS average_marks FROM dataset WHERE department = 'CSE';`, returned `[{'average_marks': 81.5}]`.
- **Query 2 (`"List the students in descending order of marks."`):** `200 OK`, `success: True`, `retry_used: False`, `451` input tokens, `22` output tokens, `4.651s` inference (`4.689s` total), SQL `SELECT name, marks, age, department FROM dataset ORDER BY marks DESC;`, returned ordered students: Priya (`91`), Sneha (`88`), Ravi (`85`), Arjun (`78`), Kiran (`73`).
- **Existing `backend/databases/nl_to_sql.db`:** Preserved untouched (`[('hospital', 7), ('hospital_data_1', 7)]`).
