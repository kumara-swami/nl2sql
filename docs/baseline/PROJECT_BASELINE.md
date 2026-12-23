# Project Baseline (Phase 0)

## Repository Snapshot

- **Workspace Root:** `c:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project`
- **Git Status:** Git is **not initialized** in the project root (no `.git` directory).
- **Backup Created in Phase 0:** `backups/source_baseline_20261217.zip` (excludes `venv`, `node_modules`, `dist`, `__pycache__`, `databases`, `uploaded_datasets`, `backend.zip`, `.env*`).
- **Pre-existing Archive Preserved:** `backend.zip` (`288,232,224` bytes) untouched.
- **Pre-existing SQLite Database Preserved:** `backend/databases/nl_to_sql.db` contains tables `hospital` (7 rows) and `hospital_data_1` (7 rows).
- **Pre-existing Uploads Preserved:** `backend/uploaded_datasets/` contains 41 dataset files (`Hospital.xlsx`, `student-data.csv`, and 39 UUID-suffixed `.xlsx` files).

## Active vs. Archived Directories

| Directory | Status | Role |
|---|---|---|
| `backend/` | **Active** | Production/development FastAPI backend (`main.py` = 2,553 lines) |
| `frontend/` | **Active** | React 19 + Vite SPA |
| `docs/` | **Created in Phase 0** | Architecture, baseline, test, and workflow documentation |
| `datasets/` | Empty | Unused placeholder directory |
| `nl_sql/` | Archived (Phase 2) | Standalone query intelligence snapshot; not imported by `backend/` |
| `schema_analyzer/` | Archived (Phase 1) | Standalone schema analyzer snapshot; not imported by `backend/` |
| `Sql_Generation and correction/` | Archived (Phase 3) | Standalone SQL generation/correction snapshot; not imported by `backend/` |
| `nl_sql_execution_verification/` | Archived (Phase 4) | Standalone execution/verification snapshot; not imported by `backend/` |
| `nl_sql_backend_integrated_phases_1_4/` | Archived (Older Copy) | Earlier integrated backend (`main.py` = 2,213 lines) lacking relationship confirmation & `test_integrated_pipeline.py` |

## Active Backend Modules & Responsibilities

| Module | File | Status at Baseline |
|---|---|---|
| API Entrypoint & Repairs | `backend/main.py` | Functional core, monolithic (2,553 lines); global mutable state; hardcoded `"NAME "` confirmation |
| Upload & Validation | `backend/dataset/uploader.py`, `validator.py` | Saves `.csv`/`.xlsx`/`.xls` with UUID suffix; no size or MIME checks |
| Dataset Parsing | `backend/dataset/processor.py` | Reads CSV/XLSX via pandas; `.xls` fails (no `xlrd`); no data cleaning |
| DB Management | `backend/database/database_manager.py` | SQLAlchemy + `to_sql`; undisposed engines cause Windows file locks |
| Schema Extraction | `backend/database/schema_extractor.py` | Extracts columns, samples, FKs, and overlap-inferred join candidates |
| Schema Manager & Analyzer | `backend/schema/schema_manager.py`, `backend/intelligence/schema_analyzer.py` | Formats schema for LLM; profiles table/column statistics |
| Query Intelligence | `backend/intelligence/intent_classifier.py`, `question_analyzer.py`, `query_planner.py` | Rule-based intent/mention detection & conservative join clarification gate |
| Language Processing | `backend/language/query_processor.py` | Extracts categorical/numeric/boolean hints; hardcoded 3-city Telugu aliases & Pattern 3 bug |
| Conversation | `backend/conversation/conversation_manager.py`, `context_resolver.py` | In-memory global list + regex WHERE merger (single-table `AND` only) |
| LLM Integration | `backend/llm/prompt_builder.py`, `qwen_client.py` | Ollama `qwen2.5:1.5b` HTTP wrapper + ~10–15KB prompt builder |
| SQL Gen / Gate / Corrector | `backend/sql/sql_generator.py`, `sql_validation_gate.py`, `sql_validator.py`, `sql_corrector.py` | AST syntax/schema/read-only/semantic checks + bounded retry; **semantic check bug blocks single-table filtered queries** |
| Execution & Verification | `backend/database/query_executor.py`, `backend/verification/*` | Hardened `sqlite3.set_authorizer` + 1000-row limit + `ResultVerifier` + English `AnswerGenerator` |
| Result, Explanation, Viz | `backend/result/result_processor.py`, `backend/explanation/sql_explainer.py`, `backend/visualization/visualization_engine.py` | `ResultProcessor` & `SQLExplainer` work; **`VisualizationEngine` broken for bar/pie charts** |

## Active Frontend Modules & Responsibilities

| File | Responsibility | Status at Baseline |
|---|---|---|
| `frontend/src/main.jsx` | Mounts `App` into `#root` | Works |
| `frontend/src/App.jsx` | Manages upload, schema check, query submit, result cards | Partial (hardcodes `dataset` table; ignores `needs_clarification`, `answer`, `conversation_history`, `success: false`) |
| `frontend/src/services/api.js` | Axios wrapper for `/upload`, `/schema`, `/query` | **Broken dependency** (`axios` missing from `package.json`/`node_modules`) |
| `frontend/src/components/DatasetUpload.jsx` | Single CSV/Excel upload form | Partial (no `/upload-multiple`) |
| `frontend/src/components/QueryInput.jsx` | Question textarea & submit button | Partial (no clarification confirmation flow) |
| `frontend/src/components/SQLDisplay.jsx` | Renders `generated_sql` | Implemented |
| `frontend/src/components/ResultTable.jsx` | Dynamic HTML table for rows/columns | Implemented |
| `frontend/src/components/ExplanationCard.jsx` | Renders SQL explanation text | Implemented |
| `frontend/src/components/Visualization.jsx` | Renders stat card & Chart.js `Pie`/`Bar`/`Line` | Partial (only stat card reachable from backend) |
| `frontend/src/index.css` / `App.css` | Styling (`App.css` is unused Vite template) | Implemented (`index.css`) |
