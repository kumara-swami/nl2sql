import axios from "axios";

export const API_BASE_URL = (
    import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

const DEFAULT_TIMEOUT_MS = Number(import.meta.env.VITE_API_TIMEOUT_MS) || 30000;
const QUERY_TIMEOUT_MS = Number(import.meta.env.VITE_QUERY_TIMEOUT_MS) || 180000;

const api = axios.create({
    baseURL: API_BASE_URL,
    timeout: DEFAULT_TIMEOUT_MS,
    headers: {
        "Content-Type": "application/json",
    },
});

const CATEGORY_TITLES = {
    clarification_required: "Clarification Required",
    sql_validation_failure: "SQL Validation Rejected",
    sql_execution_failure: "SQL Execution Failed",
    execution_timeout: "Query Execution Timed Out",
    result_verification_failure: "Result Verification Failed",
    prompt_too_large: "Prompt Size Limit Exceeded",
    model_unavailable: "LLM Service Unavailable",
    model_timeout: "Model Inference Timed Out",
    invalid_model_response: "Invalid Model Output",
    internal_error: "Server Error",
};

/**
 * Convert Axios / network / FastAPI error responses into a safe, user-friendly structure.
 */
export function normalizeApiError(err, fallbackMessage = "An unexpected error occurred.") {
    if (axios.isCancel(err) || err?.name === "CanceledError" || err?.code === "ERR_CANCELED") {
        return {
            canceled: true,
            title: "Request Canceled",
            message: "The request was superseded by a newer action.",
            category: "canceled",
            status: null,
            technical: null,
        };
    }

    const response = err?.response;
    const status = response?.status ?? null;
    const data = response?.data;

    if (!response) {
        const isTimeout = err?.code === "ECONNABORTED" || /timeout/i.test(err?.message || "");
        return {
            canceled: false,
            title: isTimeout ? "Request Timed Out" : "Backend Unreachable",
            message: isTimeout
                ? "The request took too long to complete. Please try again or simplify the query."
                : `Unable to reach the API server at ${API_BASE_URL}. Confirm the FastAPI backend is running.`,
            category: isTimeout ? "timeout" : "network_error",
            status: null,
            technical: err?.message || String(err),
        };
    }

    const detail = typeof data?.detail === "string"
        ? data.detail
        : (Array.isArray(data?.detail)
            ? data.detail.map((item) => item.msg || JSON.stringify(item)).join("; ")
            : null);

    const category = data?.error_category || data?.error_type || null;
    let title = (category && CATEGORY_TITLES[category]) || fallbackMessage;
    if (!category) {
        if (status === 400) title = "Invalid Request";
        else if (status === 403) title = "Workspace Access Denied";
        else if (status === 404) title = "Resource Not Found";
        else if (status === 409) title = "State Conflict";
        else if (status === 502) title = "Bad Gateway / Model Output";
        else if (status === 503) title = "Service Unavailable";
        else if (status === 504) title = "Gateway Timeout";
        else if (status >= 500) title = "Server Error";
    }

    const message =
        data?.message ||
        detail ||
        data?.validation_error ||
        err?.message ||
        fallbackMessage;

    const technicalParts = [];
    if (status) technicalParts.push(`HTTP ${status}`);
    if (data?.error_category) technicalParts.push(`category=${data.error_category}`);
    if (data?.error_type) technicalParts.push(`type=${data.error_type}`);
    if (data?.stage) technicalParts.push(`stage=${data.stage}`);
    if (data?.request_id) technicalParts.push(`request_id=${data.request_id}`);
    if (detail && detail !== message) technicalParts.push(`detail=${detail}`);
    if (data?.validation_error && data.validation_error !== message) {
        technicalParts.push(`validation=${data.validation_error}`);
    }

    return {
        canceled: false,
        title,
        message,
        category: category || (status ? `http_${status}` : "unknown"),
        status,
        requestId: data?.request_id || null,
        technical: technicalParts.length > 0 ? technicalParts.join(" | ") : null,
        data: data || null,
    };
}

// ================================================================
// Health & Status
// ================================================================

export const getRootStatus = async ({ signal } = {}) => {
    const response = await api.get("/", { signal });
    return response.data;
};

export const getHealth = async ({ signal } = {}) => {
    const response = await api.get("/health", { signal, timeout: 10000 });
    return response.data;
};

// ================================================================
// Workspaces
// ================================================================

export const listWorkspaces = async ({ signal } = {}) => {
    const response = await api.get("/workspaces", { signal });
    return response.data;
};

export const createWorkspace = async (name, workspaceId = null) => {
    const payload = { name: String(name || "").trim() };
    if (workspaceId && String(workspaceId).trim()) {
        payload.workspace_id = String(workspaceId).trim();
    }
    const response = await api.post("/workspaces", payload);
    return response.data;
};

export const getWorkspaceDetails = async (workspaceId, { signal } = {}) => {
    const response = await api.get(`/workspaces/${encodeURIComponent(workspaceId)}`, { signal });
    return response.data;
};

export const selectWorkspace = async (workspaceId) => {
    const response = await api.post(`/workspaces/${encodeURIComponent(workspaceId)}/select`);
    return response.data;
};

// ================================================================
// Datasets
// ================================================================

export const uploadDataset = async (
    file,
    { workspaceId, sheetName, onUploadProgress, signal } = {}
) => {
    const formData = new FormData();
    formData.append("file", file);
    if (workspaceId) formData.append("workspace_id", workspaceId);
    if (sheetName) formData.append("sheet_name", sheetName);

    const response = await api.post("/upload", formData, {
        headers: { "Content-Type": "multipart/form-data" },
        timeout: QUERY_TIMEOUT_MS,
        onUploadProgress,
        signal,
    });
    return response.data;
};

export const uploadMultipleDatasets = async (
    files,
    { workspaceId, onUploadProgress, signal } = {}
) => {
    const formData = new FormData();
    Array.from(files || []).forEach((file) => formData.append("files", file));
    if (workspaceId) formData.append("workspace_id", workspaceId);

    const response = await api.post("/upload-multiple", formData, {
        headers: { "Content-Type": "multipart/form-data" },
        timeout: QUERY_TIMEOUT_MS,
        onUploadProgress,
        signal,
    });
    return response.data;
};

export const listDatasets = async (workspaceId, { includeDeleted = false, signal } = {}) => {
    const params = {};
    if (workspaceId) params.workspace_id = workspaceId;
    if (includeDeleted) params.include_deleted = true;
    const response = await api.get("/datasets", { params, signal });
    return response.data;
};

export const getDatasetMetadata = async (datasetId, { workspaceId, signal } = {}) => {
    const response = await api.get(`/datasets/${encodeURIComponent(datasetId)}`, {
        params: workspaceId ? { workspace_id: workspaceId } : undefined,
        signal,
    });
    return response.data;
};

export const getDatasetSchema = async (datasetId, { workspaceId, signal } = {}) => {
    const response = await api.get(`/datasets/${encodeURIComponent(datasetId)}/schema`, {
        params: workspaceId ? { workspace_id: workspaceId } : undefined,
        signal,
    });
    return response.data;
};

export const getDatasetProfile = async (datasetId, { workspaceId, signal } = {}) => {
    const response = await api.get(`/datasets/${encodeURIComponent(datasetId)}/profile`, {
        params: workspaceId ? { workspace_id: workspaceId } : undefined,
        signal,
    });
    return response.data;
};

export const deleteDataset = async (datasetId, workspaceId) => {
    const response = await api.delete(`/datasets/${encodeURIComponent(datasetId)}`, {
        params: workspaceId ? { workspace_id: workspaceId } : undefined,
    });
    return response.data;
};

export const restoreDataset = async (datasetId, workspaceId) => {
    const response = await api.post(
        `/datasets/${encodeURIComponent(datasetId)}/restore`,
        null,
        { params: workspaceId ? { workspace_id: workspaceId } : undefined }
    );
    return response.data;
};

// ================================================================
// Schema & Relationships
// ================================================================

export const getSchema = async (workspaceId, { signal } = {}) => {
    const response = await api.get("/schema", {
        params: workspaceId ? { workspace_id: workspaceId } : undefined,
        signal,
    });
    return response.data;
};

export const getRelationships = async (workspaceId = "default", { includeStale = true, signal } = {}) => {
    const response = await api.get(`/workspaces/${encodeURIComponent(workspaceId)}/relationships`, {
        params: { include_stale: includeStale },
        signal,
    });
    return response.data;
};

export const confirmRelationship = async (
    workspaceId = "default",
    relationshipId,
    { reconfirm = false } = {}
) => {
    const response = await api.post(
        `/workspaces/${encodeURIComponent(workspaceId)}/relationships/${encodeURIComponent(relationshipId)}/confirm`,
        null,
        { params: reconfirm ? { reconfirm: true } : undefined }
    );
    return response.data;
};

export const rejectRelationship = async (workspaceId = "default", relationshipId) => {
    const response = await api.post(
        `/workspaces/${encodeURIComponent(workspaceId)}/relationships/${encodeURIComponent(relationshipId)}/reject`
    );
    return response.data;
};

// ================================================================
// Persistent Conversations & NL-to-SQL Queries
// ================================================================

export const createConversation = async (
    workspaceId = "default",
    { title = null, conversationId = null, preferredLanguage = null } = {}
) => {
    const payload = {};
    if (title) payload.title = title;
    if (conversationId) payload.conversation_id = conversationId;
    if (preferredLanguage) payload.preferred_language = preferredLanguage;
    const response = await api.post(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations`,
        payload
    );
    return response.data;
};

export const listConversations = async (
    workspaceId = "default",
    { limit = 50, offset = 0, includeArchived = false, signal } = {}
) => {
    const response = await api.get(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations`,
        { params: { limit, offset, include_archived: includeArchived }, signal }
    );
    return response.data;
};

export const getConversation = async (
    workspaceId = "default",
    conversationId,
    { limit = 100, offset = 0, signal } = {}
) => {
    const response = await api.get(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}`,
        { params: { limit, offset }, signal }
    );
    return response.data;
};

export const getConversationState = async (workspaceId = "default", conversationId, { signal } = {}) => {
    const response = await api.get(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}/state`,
        { signal }
    );
    return response.data;
};

export const sendConversationMessage = async (
    workspaceId = "default",
    conversationId,
    message,
    { datasetId, expectedRevision, idempotencyKey, preferredLanguage, signal } = {}
) => {
    const payload = { message };
    if (datasetId) payload.dataset_id = datasetId;
    if (expectedRevision !== undefined && expectedRevision !== null) {
        payload.expected_revision = expectedRevision;
    }
    if (idempotencyKey) payload.idempotency_key = idempotencyKey;
    if (preferredLanguage) payload.preferred_language = preferredLanguage;

    const response = await api.post(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}/messages`,
        payload,
        { timeout: QUERY_TIMEOUT_MS, signal }
    );
    return response.data;
};

export const resetConversationContext = async (workspaceId = "default", conversationId) => {
    const response = await api.post(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}/reset`
    );
    return response.data;
};

export const deleteConversation = async (workspaceId = "default", conversationId) => {
    const response = await api.delete(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}`
    );
    return response.data;
};

export const processQuery = async (
    query,
    { workspaceId, datasetId, conversationId, expectedRevision, idempotencyKey, preferredLanguage, signal } = {}
) => {
    const payload = { query };
    if (workspaceId) payload.workspace_id = workspaceId;
    if (datasetId) payload.dataset_id = datasetId;
    if (conversationId) payload.conversation_id = conversationId;
    if (expectedRevision !== undefined && expectedRevision !== null) {
        payload.expected_revision = expectedRevision;
    }
    if (idempotencyKey) payload.idempotency_key = idempotencyKey;
    if (preferredLanguage) payload.preferred_language = preferredLanguage;

    const response = await api.post("/query", payload, {
        timeout: QUERY_TIMEOUT_MS,
        signal,
    });
    return response.data;
};

export default api;
