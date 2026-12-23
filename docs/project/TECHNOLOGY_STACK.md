# Technology Stack (Updated After Phase 7)

All versions below were verified directly from `backend/venv`, `backend/requirements.txt`, `frontend/package.json`, `frontend/node_modules`, `node -v`, `npm -v`, and `ollama --version`. Phase 7 introduced no new external Python or npm dependencies; multilingual processing uses Python stdlib (`unicodedata`, `re`, `functools.lru_cache`) alongside the existing SQLGlot, FastAPI, SQLAlchemy, React, and Ollama stack.

## Frontend

| Technology | Declared Version (`frontend/package.json`) | Notes |
|---|---|---|
| React | `^19.2.8` | Installed in `frontend/node_modules` |
| React DOM | `^19.2.8` | Installed in `frontend/node_modules` |
| Vite | `^8.3.0` | Build tool & dev server (`@vitejs/plugin-react ^6.1.1`) |
| Axios | `^1.22.0` | Declared in `frontend/package.json` & installed in `frontend/node_modules/axios` |
| Chart.js | `^4.5.1` | Installed in `frontend/node_modules` |
| `react-chartjs-2` | `^5.3.1` | Installed in `frontend/node_modules` |
| ESLint | `^10.10.0` | Configured via `frontend/eslint.config.js` |

## Backend (`backend/venv` — Python `3.13.1`)

Manifests: `backend/requirements.txt` (runtime) and `backend/requirements-dev.txt` (includes `httpx==0.28.1` for FastAPI `TestClient`). No new external dependencies were required for Phase 2.

| Technology | Installed Version | Role in Active Codebase |
|---|---|---|
| FastAPI | `0.141.1` | REST API framework (`backend/main.py`) |
| Uvicorn | `0.52.4` | ASGI server |
| Starlette | `1.6.0` | Underlying ASGI toolkit |
| Pydantic | `2.13.5` | Request validation (`QueryRequest`, `WorkspaceCreateRequest`, `ConversationCreateRequest`, `ConversationMessageRequest`) |
| `python-multipart` | `0.0.32` | `UploadFile` form parsing |
| Pandas | `3.0.5` | CSV & Excel ingestion (`dataset/processor.py`) and `to_sql` DB loading |
| `openpyxl` | `3.1.5` | `.xlsx` OOXML archive & worksheet validation/parsing |
| `xlrd` | `2.0.2` | `.xls` OLE2 legacy workbook validation/parsing |
| SQLAlchemy | `2.0.52` | Persistent metadata & conversation registry (`storage/registry.py`: workspaces, datasets, relationships, conversations, messages, dialogue states), SQLite engines (`NullPool`), schema inspection |
| `sqlite3` (stdlib) | Python 3.13 stdlib | Hardened read-only query execution (`mode=ro`, `PRAGMA query_only=ON`, allow/deny `set_authorizer`, `set_progress_handler` timeout, `:p_k` bound parameters, incremental `fetchmany`) (`database/query_executor.py`) |
| SQLGlot | `30.18.0` | SQLite parsing, AST read-only & complexity guards, literal parameterization (`sql_parameterizer.py`), schema/CTE/subquery validation (`sql_validator.py`), plan-to-SQL consistency (`sql_consistency.py`), explanation (`sql_explainer.py`) |
| Requests | `2.34.2` | Synchronous HTTP calls to Ollama (`llm/qwen_client.py`) |
| `httpx` (dev) | `0.28.1` | Required by `fastapi.testclient.TestClient` |

### Unused Packages Still in `backend/venv` (Not in `backend/requirements.txt`)

`torch 2.14.0`, `transformers 5.17.0`, `accelerate 1.15.0`, `huggingface_hub 1.32.0`, `safetensors 0.8.0`, `tokenizers 0.23.2`, `sympy 1.14.0`, `networkx 3.6.1`.

## Language Model & Runtime

| Component | Observed Configuration |
|---|---|
| Runtime | Ollama `0.40.23` (`http://localhost:11434`) |
| Model Identifier | `qwen2.5:1.5b` (Ollama ID `65ec06548149`, size `986 MB`) |
| Inference Mode | Local CPU HTTP API (`/api/generate`, `stream: False`, `temperature: 0`, `num_ctx: 4096`, `num_predict: 256` in `SQLGenerator`/`SQLCorrector`) |
