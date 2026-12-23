# Phase 8 — API Integration Matrix

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Backend Source:** `backend/main.py` (26 FastAPI routes)  
**Frontend Client:** `frontend/src/services/api.js` (centralized Axios layer with `VITE_API_BASE_URL` and `normalizeApiError`)

---

## 1. Endpoint-by-Endpoint Integration Status

| # | Method | Path | `api.js` Function | Query / Body Parameters | Frontend Consumer(s) | Status |
|---|---|---|---|---|---|---|
| 1 | `GET` | `/` | `getRootStatus()` | None | Exported helper (health uses `/health`) | Integrated in client; not polled separately |
| 2 | `GET` | `/health` | `getHealth()` | None | `AppContext`, `AppShell` status pill, `DashboardPage`, `SQLAssistantPage`, `SettingsPage` | **Integrated** |
| 3 | `POST` | `/workspaces` | `createWorkspace(name, workspaceId)` | `{ name, workspace_id? }` | `WorkspacesPage` create modal | **Integrated** |
| 4 | `GET` | `/workspaces` | `listWorkspaces()` | None | `AppContext`, `AppShell` selector, `WorkspacesPage` | **Integrated** |
| 5 | `GET` | `/workspaces/{workspace_id}` | `getWorkspaceDetails(workspaceId)` | Path: `workspace_id` | `WorkspacesPage` details panel | **Integrated** |
| 6 | `POST` | `/workspaces/{workspace_id}/select` | `selectWorkspace(workspaceId)` | Path: `workspace_id` | `AppContext.switchWorkspace` (topbar & WorkspacesPage) | **Integrated** |
| 7 | `GET` | `/workspaces/{workspace_id}/relationships` | `getRelationships(workspaceId, { includeStale })` | Query: `include_stale=true` | `AppContext`, `DashboardPage`, `SchemaManagerPage` | **Integrated** |
| 8 | `POST` | `/workspaces/{workspace_id}/relationships/{relationship_id}/confirm` | `confirmRelationship(workspaceId, relId, { reconfirm })` | Query: `reconfirm=true\|false` | `SchemaManagerPage` confirmation/reconfirm modal | **Integrated** |
| 9 | `POST` | `/workspaces/{workspace_id}/relationships/{relationship_id}/reject` | `rejectRelationship(workspaceId, relId)` | Path params | `SchemaManagerPage` rejection warning modal | **Integrated** |
| 10 | `POST` | `/workspaces/{workspace_id}/conversations` | `createConversation(workspaceId, opts)` | `{ title?, conversation_id?, preferred_language? }` | `SQLAssistantPage` (New / auto-create on first send) | **Integrated** |
| 11 | `GET` | `/workspaces/{workspace_id}/conversations` | `listConversations(workspaceId, opts)` | Query: `limit`, `offset`, `include_archived` | `AppContext`, `DashboardPage`, `SQLAssistantPage`, `QueryHistoryPage` | **Integrated** |
| 12 | `GET` | `/workspaces/{workspace_id}/conversations/{conversation_id}` | `getConversation(workspaceId, cid, opts)` | Query: `limit`, `offset` | `SQLAssistantPage`, `QueryHistoryPage` | **Integrated** |
| 13 | `GET` | `/workspaces/{workspace_id}/conversations/{conversation_id}/state` | `getConversationState(workspaceId, cid)` | Path params | `SQLAssistantPage` staleness & revision banner | **Integrated** |
| 14 | `POST` | `/workspaces/{workspace_id}/conversations/{conversation_id}/reset` | `resetConversationContext(workspaceId, cid)` | Path params | `SQLAssistantPage` Reset Context action | **Integrated** |
| 15 | `DELETE` | `/workspaces/{workspace_id}/conversations/{conversation_id}` | `deleteConversation(workspaceId, cid)` | Path params | `SQLAssistantPage` delete modal | **Integrated** |
| 16 | `POST` | `/workspaces/{workspace_id}/conversations/{conversation_id}/messages` | `sendConversationMessage(workspaceId, cid, message, opts)` | `{ message, dataset_id?, expected_revision?, idempotency_key?, preferred_language? }` | `SQLAssistantPage` composer | **Integrated** *(see Defect #1 below)* |
| 17 | `POST` | `/upload` | `uploadDataset(file, opts)` | Multipart: `file`, `workspace_id?`, `sheet_name?` | `DatasetUploadModal` (single file) | **Integrated** |
| 18 | `POST` | `/upload-multiple` | `uploadMultipleDatasets(files, opts)` | Multipart: `files[]`, `workspace_id?` | `DatasetUploadModal` (multiple files) | **Integrated** |
| 19 | `GET` | `/datasets` | `listDatasets(workspaceId, { includeDeleted })` | Query: `workspace_id?`, `include_deleted=true` | `AppContext`, `DashboardPage`, `DatasetsPage`, `SQLAssistantPage` | **Integrated** |
| 20 | `GET` | `/datasets/{dataset_id}` | `getDatasetMetadata(datasetId, opts)` | Query: `workspace_id?` | `DatasetDetailPage` | **Integrated** |
| 21 | `GET` | `/datasets/{dataset_id}/schema` | `getDatasetSchema(datasetId, opts)` | Query: `workspace_id?` | `DatasetDetailPage` (columns & sample values) | **Integrated** |
| 22 | `GET` | `/datasets/{dataset_id}/profile` | `getDatasetProfile(datasetId, opts)` | Query: `workspace_id?` | `DatasetDetailPage` (stored & live table profile) | **Integrated** |
| 23 | `DELETE` | `/datasets/{dataset_id}` | `deleteDataset(datasetId, workspaceId)` | Query: `workspace_id?` | `DatasetsPage` soft-delete modal | **Integrated** |
| 24 | `POST` | `/datasets/{dataset_id}/restore` | `restoreDataset(datasetId, workspaceId)` | Query: `workspace_id?` | `DatasetsPage` Soft-Deleted tab | **Integrated** |
| 25 | `GET` | `/schema` | `getSchema(workspaceId)` | Query: `workspace_id?` | `AppContext`, `DashboardPage`, `SchemaManagerPage`, `SQLAssistantPage` | **Integrated** |
| 26 | `POST` | `/query` | `processQuery(query, opts)` | `{ query, workspace_id?, dataset_id?, conversation_id?, expected_revision?, idempotency_key?, preferred_language? }` | Exported helper (Assistant uses persistent conversation `/messages` endpoint so history is never fragmented) | Integrated in client; UI prefers persistent `/messages` |

---

## 2. Backend Contract Gaps & Documented Limitations

| Capability | Status | Explanation |
|---|---|---|
| Delete / deactivate workspace | Not available in backend | No `DELETE /workspaces/{id}` route exists; UI omits fake deletion controls and notes preservation. |
| Paginated raw dataset row preview | Not available in backend | No `/datasets/{id}/preview` or `/rows` route exists; UI displays backend `stored_profile`, `live_table_profile`, and `sample_values` (max 20/col) and links to SQL Assistant for row queries. |
| Dedicated flat query history endpoint | Not available in backend | No `GET /queries` route exists; `QueryHistoryPage` aggregates real persisted conversation turns from `/workspaces/{id}/conversations` and notes that full row payloads are not persisted in SQLite conversation history. |
| User authentication & RBAC | Not available in backend | Deferred to a future phase; no fake login/profile UI is fabricated. |
| Per-message `preferred_language` forwarding in `submit_conversation_message` | **Defect #1** (`backend/main.py:2852`) | `ConversationMessageRequest` accepts `preferred_language`, and `_execute_query_pipeline` reads it, but `submit_conversation_message` constructs `QueryRequest(...)` without `preferred_language=request.preferred_language`. Fixed with a minimal 1-line addition in `backend/main.py` (or verified status reported in implementation report). |
| Persisted visualization/explanation on reload | Not persisted in backend `conversation_messages` | Backend persists `original_message`, `normalized_message`, `source_language`, `timestamp`, `query_revision`, `processing_status`, `generated_sql`, and `result_metadata`. Rich `ResultTable`/`Visualization`/`ExplanationCard` payloads display in full during the active session and fall back honestly to persisted SQL + metadata after reload. |
