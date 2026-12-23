# Phase 8 — Frontend Audit & API Integration Inventory

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Audit Date:** 2026-12-23  
**Scope:** Complete pre-implementation audit of `frontend/` and `backend/main.py` (all 26 FastAPI endpoints).  
**Pre-Change Backup:** `backups/frontend_phase8_prechange_20261223_102835.zip` (21 files, 89,913 bytes, `testzip() == None`)  
**Protected-Module Hash Baseline:** `backups/phase8_protected_hashes_before.txt` (25 files covering `backend/language/`, `backend/conversation/`, `backend/llm/`, `backend/sql/`, `backend/evaluation/`, and `backend/intelligence/query_ir.py`)

---

## 1. Environment Snapshot

| Item | Observed State | Notes |
|---|---|---|
| OS / Shell | Windows, PowerShell 5.1 | `npm.ps1` blocked by execution policy; use `npm.cmd` |
| Node.js / npm | `v24.11.0` / `11.6.1` | `frontend/node_modules` absent in fresh clone (restoring via `npm.cmd ci`) |
| Python | `Python 3.13.1` | `backend/venv` absent in fresh clone; system Python lacks `fastapi`/`sqlalchemy`/`pandas`/`sqlglot` |
| Ollama (`http://localhost:11434`) | Unreachable (timeout in sandbox) | Will explicitly distinguish live-model verification vs API/UI verification |
| Production DB & uploads | Not present in fresh clone (`backend/databases/*.db`, `backend/uploaded_datasets/` are gitignored) | No production assets will be altered or fabricated |

---

## 2. Existing Frontend Inventory

### Directory Structure (`frontend/src/`)
| File | Role | Reusable? | Notes / Issues |
|---|---|---|---|
| `main.jsx` | React 19 entry point (`StrictMode`) | Yes | Loads `./index.css` and `<App />` |
| `index.css` | Global flat CSS (368 lines) | Replace | No design tokens, no sidebar/drawer, basic Arial styling, hard-coded colors |
| `App.css` | Unused Vite boilerplate (184 lines) | Remove/unused | Dead template CSS (`.hero`, `#next-steps`, `.counter`) never imported |
| `App.jsx` | Monolithic single-page app (704 lines) | Refactor | Mixes upload, dataset info, relationships, conversations, query input, results, and error state in one scrolling column |
| `services/api.js` | Axios API client (189 lines) | Extend | Hardcodes `http://127.0.0.1:8000` (no env var), no timeout/interceptor/error normalizer, misses 11 backend endpoints & query params |
| `components/DatasetUpload.jsx` | Basic file input uploader (105 lines) | Replace | No drag-and-drop, no progress bar, no client-side size/extension check, no multi-upload or Excel sheet name support |
| `components/QueryInput.jsx` | Query form + language `<select>` (87 lines) | Replace | Missing `transliterated_te` hint/mode explanation, no Enter/Ctrl+Enter shortcut, no stop/duplicate guard |
| `components/SQLDisplay.jsx` | Bare `<pre>` SQL box (20 lines) | Replace | No copy button, collapse toggle, validation status badges, or execution stage separation |
| `components/ExplanationCard.jsx` | Bare explanation card (26 lines) | Replace | Ignores `explanation.language`, answer summary, warnings, and execution metadata |
| `components/ResultTable.jsx` | Simple HTML table (102 lines) | Replace | Renders `null` as `""`, no pagination/bounded rendering, no sorting/column formatting, no truncation banner |
| `components/Visualization.jsx` | Chart.js wrapper (188 lines) | Enhance | Supports `single_value`, `pie`, `bar`, `line`; lacks chart title, accessible legend/fallback table, responsive options, and error guards |
| `components/RelationshipPanel.jsx` | Flat relationship list (105 lines) | Replace | Only shows buttons for `suggested`; no confirmation warning modal, no stale/reconfirm support, no declared/rejected tabs, no schema diagram |

### Missing Architecture Elements
- **Design System:** No CSS custom properties/tokens, no typography scale, no semantic status colors, no spacing/radius/shadow system, no reusable primitives (`Button`, `Badge`, `Card`, `Modal`, `Drawer`, `EmptyState`, `Skeleton`, `Tabs`, `Toast`).
- **Routing / Navigation:** No multi-view application shell, no desktop sidebar, no mobile drawer, no breadcrumbs, no URL hash/state navigation.
- **State Management:** No Workspace Context, no stale-request cancellation (`AbortController` / request-token guards) when switching workspaces.
- **Dedicated Views Missing:** Dashboard, Workspace Manager, Dataset Manager + Dataset Details/Profile, Schema Manager (with visual ER/relationship diagram), Query History, Settings / System Diagnostics.

---

## 3. Backend Configuration Limits (Verified from Source)

### Dataset Upload Limits (`backend/dataset/config.py`)
- Allowed extensions: `.csv`, `.xlsx`, `.xls`
- `max_upload_bytes`: `25 * 1024 * 1024` (25 MB)
- `max_rows`: `100,000`
- `max_columns`: `200`
- `max_sheets`: `20`
- `max_sample_values`: `20`
- CSV encodings: `utf-8-sig`, `utf-8`, `cp1252`, `latin-1`
- CSV delimiters: `,`, `;`, `\t`, `|`

### SQL Execution & Validation Limits (`backend/sql/execution_config.py`)
- `max_execution_time_s`: `10.0` s
- `max_sql_length`: `10,000` chars
- `max_joins`: `8`, `max_ctes`: `5`, `max_subqueries`: `6`, `max_subquery_depth`: `6`
- `max_limit`: `1,000`, `max_output_rows`: `1,000`, `max_output_columns`: `100`
- `max_concurrent_executions`: `4`

### Supported Language Modes (`backend/language/localization.py`)
- `SUPPORTED_LANGUAGES`: `en`, `te`, `mixed`, `transliterated_te`
- `resolve_response_language(preferred_language, detected_language)`: accepts explicit preference `en`, `te`, `mixed` (and maps `transliterated_te` detection to `te` response language).
- Note: `preferred_language` accepts `""` (Auto), `"en"`, `"te"`, `"mixed"`. Input questions support English, Telugu (`తెలుగు`), Mixed English–Telugu, and Transliterated Telugu.

### Visualization Engine (`backend/visualization/visualization_engine.py`)
- Returns `chart_type` values: `"single_value"`, `"pie"` (when `len(rows) <= 8`), `"bar"` (when `len(rows) > 8`), or `null` (`visualizable: false`).
- Frontend `Visualization.jsx` also supports `"line"` if returned by backend metadata.
- Note from Phase 7.1 report: `visualization_engine.py` has a known limitation (no `line` detection for time series; pie/bar heuristic only), which is backend logic left untouched in Phase 8.

---

## 4. Complete Backend API Integration Inventory (26 Endpoints)

| # | Method & Path | Params / Request Body | Response Structure (Key Fields) | Error Statuses | Existing `api.js` | Frontend Feature |
|---|---|---|---|---|---|---|
| 1 | `GET /` | None | `{ message, status }` | — | Missing | Optional root status |
| 2 | `GET /health` | None | `{ status, workspace_id, registry_path, database_loaded, schema_loaded, ollama: { connected, model_available, model, error } }` | — | Missing | Top bar status, Dashboard, Settings |
| 3 | `POST /workspaces` | `{ name, workspace_id? }` | `{ success, workspace }` | 400 | Yes | Workspaces page (Create) |
| 4 | `GET /workspaces` | None | `{ success, active_workspace_id, workspaces[] }` | — | Yes (unused in UI!) | Global workspace selector, Dashboard, Workspaces |
| 5 | `GET /workspaces/{workspace_id}` | Path: `workspace_id` | `{ success, workspace, datasets[], tables[], consistency: { ok, missing_tables[], unregistered_tables[] } }` | 404, 409 | Missing | Workspace details, Dashboard |
| 6 | `POST /workspaces/{workspace_id}/select` | Path: `workspace_id` | `{ success, workspace, tables[], schema }` | 404, 409 | Yes (unused in UI!) | Active workspace switching |
| 7 | `GET /workspaces/{workspace_id}/relationships` | Path: `workspace_id`; Query: `include_stale=false` | `{ success, workspace_id, schema_fingerprint, count, relationships[], declared[], suggested[], confirmed[], rejected[], stale[], graph }` | 404, 409 | Partial (missing `include_stale`) | Schema Manager, SQL Assistant |
| 8 | `POST /workspaces/{workspace_id}/relationships/{relationship_id}/confirm` | Path: `workspace_id`, `relationship_id`; Query: `reconfirm=false` | `{ success, workspace_id, relationship, graph }` | 403, 404, 409 | Partial (missing `reconfirm`) | Schema Manager (confirm & stale reconfirm) |
| 9 | `POST /workspaces/{workspace_id}/relationships/{relationship_id}/reject` | Path: `workspace_id`, `relationship_id` | `{ success, workspace_id, relationship, graph }` | 403, 404, 409 | Yes | Schema Manager (reject) |
| 10 | `POST /workspaces/{workspace_id}/conversations` | Path: `workspace_id`; Body: `{ title?, conversation_id?, preferred_language? }` | `{ success, workspace_id, conversation }` | 400, 404, 409 | Yes | SQL Assistant (new conversation) |
| 11 | `GET /workspaces/{workspace_id}/conversations` | Path: `workspace_id`; Query: `limit=50`, `offset=0`, `include_archived=false` | `{ success, workspace_id, conversations[], total, limit, offset }` | 404 | Partial (missing `include_archived`) | SQL Assistant sidebar, History, Dashboard |
| 12 | `GET /workspaces/{workspace_id}/conversations/{conversation_id}` | Path: `workspace_id`, `conversation_id`; Query: `limit=100`, `offset=0` | `{ success, workspace_id, conversation: { ..., messages[], state } }` | 403, 404 | Partial (missing `limit`/`offset`) | SQL Assistant thread, Query History |
| 13 | `GET /workspaces/{workspace_id}/conversations/{conversation_id}/state` | Path: `workspace_id`, `conversation_id` | `{ success, workspace_id, conversation_id, query_revision, status, state, state_validation }` | 403, 404, 409 | Yes (unused in UI!) | SQL Assistant context/staleness badge |
| 14 | `POST /workspaces/{workspace_id}/conversations/{conversation_id}/reset` | Path: `workspace_id`, `conversation_id` | `{ success, message, workspace_id, conversation }` | 403, 404, 409 | Yes | SQL Assistant (reset query context) |
| 15 | `DELETE /workspaces/{workspace_id}/conversations/{conversation_id}` | Path: `workspace_id`, `conversation_id` | `{ success, message, ... }` | 403, 404 | Yes | SQL Assistant, History |
| 16 | `POST /workspaces/{workspace_id}/conversations/{conversation_id}/messages` | Path: `workspace_id`, `conversation_id`; Body: `{ message?, query?, question?, dataset_id?, expected_revision?, idempotency_key?, preferred_language? }` | Same pipeline dict as `POST /query` | 400, 403, 404, 409, 502, 503, 504, 500 | Yes | SQL Assistant (send query/follow-up) |
| 17 | `POST /upload` | Multipart: `file`, `workspace_id?`, `sheet_name?` | `{ success, message, workspace_id, dataset_id, filename, file_format, table_name, selected_sheet, stored_path, dataset, database, schema, schema_profile, tables }` | 400, 404, 500 | Yes (no progress callback) | Datasets (upload) |
| 18 | `POST /upload-multiple` | Multipart: `files[]`, `workspace_id?` | `{ success, message, workspace_id, uploaded_datasets[], database, tables, schema, schema_profile }` | 400, 404, 500 | Missing | Datasets (multi-file upload) |
| 19 | `GET /datasets` | Query: `workspace_id?`, `include_deleted=false` | `{ success, workspace_id, count, datasets[] }` | 404 | Partial (missing `include_deleted`) | Datasets list, Dashboard, SQL Assistant dataset scope |
| 20 | `GET /datasets/{dataset_id}` | Path: `dataset_id`; Query: `workspace_id?` | `{ success, dataset }` | 403, 404 | Missing | Dataset details |
| 21 | `GET /datasets/{dataset_id}/schema` | Path: `dataset_id`; Query: `workspace_id?` | `{ success, dataset_id, workspace_id, table_name, schema }` | 400, 403, 404, 409 | Missing | Dataset details (schema tab) |
| 22 | `GET /datasets/{dataset_id}/profile` | Path: `dataset_id`; Query: `workspace_id?` | `{ success, dataset_id, workspace_id, table_name, stored_profile, column_mapping, live_table_profile }` | 403, 404, 409 | Missing | Dataset details (profile & statistics tab) |
| 23 | `DELETE /datasets/{dataset_id}` | Path: `dataset_id`; Query: `workspace_id?` | `{ success, message, dataset }` (soft-delete) | 403, 404, 409 | Yes (unused in UI!) | Datasets list (soft-delete) |
| 24 | `POST /datasets/{dataset_id}/restore` | Path: `dataset_id`; Query: `workspace_id?` | `{ success, message, dataset }` | 403, 404, 409 | Missing | Datasets list (restore soft-deleted) |
| 25 | `GET /schema` | Query: `workspace_id?` | `{ success, workspace_id, workspace, datasets[], schema, schema_profile, tables[], formatted_schema, consistency }` | 404, 409 | Yes | Schema Manager, Dashboard, SQL Assistant |
| 26 | `POST /query` | Body: `{ query?, question?, workspace_id?, dataset_id?, conversation_id?, expected_revision?, idempotency_key?, preferred_language? }` | Pipeline response: `{ success, request_id, conversation_id, message_id, query_revision, workspace_id, dataset_id, error_category, error_type, stage, message, needs_clarification, requires_clarification, clarification_type, confirmation_prompt, original_question, processed_query, resolved_query, detected_language, response_language, language_detection, multilingual_normalization, query_plan, query_ir_summary, is_follow_up, follow_up_classification, patch_operations, result_metadata, state_validation, retry_used, deterministic_repair_used, sql_correction, original_generated_sql, generated_sql, validations, execution, verification, answer, result, explanation, visualization, inference_metrics, conversation_context }` | 400, 403, 404, 409, 502, 503, 504, 500 | Yes | SQL Assistant (stateless fallback) |

---

## 5. Genuine Backend Integration Defect & API Gaps Found

### Defect #1 (Genuine integration bug in `backend/main.py`, NOT in protected modules)
- **Location:** `backend/main.py`, lines 2841–2858 (`submit_conversation_message`).
- **Evidence:** `ConversationMessageRequest` defines `preferred_language: str | None = None` (line 2399), and `_execute_query_pipeline` reads `request.preferred_language` (line 3779), **but** `submit_conversation_message` constructs `QueryRequest(...)` without passing `preferred_language=request.preferred_language`.
- **Impact:** Changing the response language preference in an existing conversation is silently ignored by `POST /workspaces/{ws}/conversations/{cid}/messages`.
- **Resolution plan:** Wait until backend Python test environment is verified; if tests can run, apply the minimal 1-line fix `preferred_language=request.preferred_language` in `backend/main.py` and re-run the full backend regression suite. If tests cannot run here, document as a verified defect rather than making an untested edit.

### Genuine Backend API Gaps (Frontend must NOT fabricate)
| Feature Requested | Backend Reality | Frontend Approach |
|---|---|---|
| Delete / deactivate workspace | No `DELETE /workspaces/{id}` endpoint | Do not render fake delete button; document limitation in Workspaces view & report |
| Paginated raw dataset row preview | No `GET /datasets/{id}/preview` or `/rows` endpoint | Display backend-provided `stored_profile`, `live_table_profile`, `column_mapping`, and bounded `sample_values` (up to 20 distinct values/col) from `/datasets/{id}/profile` & `/schema`, with a clear note that full row-level preview requires a backend endpoint (or users can query the table via SQL Assistant) |
| Dedicated global query history endpoint | No `GET /queries` or `/workspaces/{id}/history` | Aggregate real persisted messages from `GET /workspaces/{ws}/conversations` + `GET /workspaces/{ws}/conversations/{cid}` (explicitly labeling source as persisted conversation turns) |
| Authentication / User profile | No auth/RBAC endpoints exist | Do NOT create fake login/users/avatars; clearly show "Local Workspace Session (No Auth Configured)" in Settings/Top Bar |
| Dataset upload progress from server | Standard multipart POST | Use Axios `onUploadProgress` for real browser→API upload transfer progress, then indeterminate "Processing & profiling dataset..." phase |
| Schema diagram layout persistence | Backend exposes tables, PKs, FKs, and relationship edges | Deterministic client-side SVG ER diagram computed from real `/schema` + `/relationships` data with zoom/pan/scroll + accessible table fallback |

---

## 6. Visual & Usability Issues in Existing Frontend

1. **Flat Single-Column Layout:** All features stacked vertically in a 1100px column; requires excessive scrolling between upload, relationships, conversations, query input, and results.
2. **Dark Header / Raw Styling:** Dated generic Arial styling, no visual hierarchy, no brand mark, no icons, no active workspace badge.
3. **Missing Core Workflows:** Cannot browse/create/switch workspaces, inspect multiple datasets or profiles, soft-delete/restore datasets, inspect stale/rejected/declared relationships, or view query history.
4. **Poor SQL & Validation Communication:** Only shows raw SQL text in a dark box — cannot distinguish SQL generated vs validated vs executed vs returned, no copy button, no validation check chips, no diagnostic collapse panel.
5. **Unusable Mobile Chat & Tables:** Long horizontal button lists for conversations, wide un-paginated tables, and cramped controls on narrow screens (`360px`–`390px`).
6. **Weak Error Handling:** Collapses rich backend error categories (`sql_validation_failure`, `execution_timeout`, `model_unavailable`, `model_timeout`, `clarification_required`) into a single plain red `<p>`.
7. **Zero Accessibility Structure:** Missing `<nav>`, `<main>` landmarks, `aria-current`, focus rings, confirmation dialogs with keyboard `Escape`, and accessible labels on icon buttons (`"x"` delete button).
