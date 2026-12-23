# Environment Report (Phase 0)

Verified without modifying or installing any packages.

## 1. Operating System & Workspace

- **OS:** Windows (`c:\Users\S KUMARASWAMI\OneDrive\Desktop\NLP-to-SQL-Project`)
- **Shell:** Windows PowerShell 5.1

## 2. Backend Environment

- **Active Virtual Environment:** `backend/venv/`
- **Python Version:** `Python 3.13.1` (`backend\venv\Scripts\python.exe`)
- **Dependency Manifests:**
  - `backend/requirements.txt`: **MISSING**
  - `backend/pyproject.toml`: **MISSING**
  - `nl_sql_backend_integrated_phases_1_4/backend/requirements.txt`: Present (9 packages: `fastapi`, `uvicorn[standard]`, `python-multipart`, `pandas`, `SQLAlchemy`, `sqlglot`, `requests`, `openpyxl`, `xlrd`)
- **Key Installed Packages (`backend/venv`):**
  - `fastapi==0.141.1`, `uvicorn==0.52.4`, `starlette==1.6.0`, `pydantic==2.13.5`, `python-multipart==0.0.32`
  - `pandas==3.0.5`, `numpy==2.5.3`, `openpyxl==3.1.5`
  - `SQLAlchemy==2.0.52`, `sqlglot==30.18.0`, `requests==2.34.2`, `httpx==0.28.1`
  - Unused ML packages present: `torch==2.14.0`, `transformers==5.17.0`, `accelerate==1.15.0`, `huggingface_hub==1.32.0`, `safetensors==0.8.0`, `tokenizers==0.23.2`
- **Missing Backend Packages:**
  - `xlrd`: **Not installed** (required by pandas for legacy `.xls` files)
  - `pytest`: **Not installed** (required by archived sub-bundle test files)

## 3. Frontend Environment

- **Node.js Version:** `v22.16.0`
- **npm Version:** `10.9.2`
- **Manifests:** `frontend/package.json`, `frontend/package-lock.json`, `frontend/vite.config.js`, `frontend/eslint.config.js`
- **Scripts (`package.json`):** `dev` (`vite`), `build` (`vite build`), `lint` (`eslint .`), `preview` (`vite preview`)
- **Declared Dependencies:**
  - `react`: `^19.2.8`
  - `react-dom`: `^19.2.8`
  - `chart.js`: `^4.5.1`
  - `react-chartjs-2`: `^5.3.1`
- **Dependency Mismatch (`axios`):**
  - `frontend/src/services/api.js` imports `axios` on line 1.
  - `axios` is **NOT** in `frontend/package.json`, `frontend/package-lock.json`, or `frontend/node_modules`.
  - Diagnostic check (`require.resolve('axios')` from `frontend/`) revealed Node/Vite accidentally resolved `axios` from a stray user-level folder `C:\Users\S KUMARASWAMI\node_modules\axios\dist\node\axios.cjs`. On any clean machine, `frontend` build/dev will fail.

## 4. Ollama & Model Environment

- **Ollama CLI Version:** `0.40.23`
- **Service Endpoint:** `http://localhost:11434` — **Accessible** (`/api/tags` returned HTTP 200)
- **Installed Models (`ollama list`):**
  - `qwen2.5:1.5b` (ID `65ec06548149`, size `986 MB`)
- **Configuration Match:** `QwenClient` (`backend/llm/qwen_client.py`) defaults to `model_name="qwen2.5:1.5b"` and `base_url="http://localhost:11434"`, matching the local Ollama instance.

## 5. Environment Variables

- No `.env` files exist anywhere in the project.
- No `os.environ` / `os.getenv` references exist in `backend/` or `frontend/src/`.
