import axios from "axios";

const API_BASE_URL = "http://127.0.0.1:8000";

const api = axios.create({
    baseURL: API_BASE_URL,
    headers: {
        "Content-Type": "application/json"
    }
});

export const uploadDataset = async (file, { workspaceId, sheetName } = {}) => {
    const formData = new FormData();

    formData.append("file", file);
    if (workspaceId) {
        formData.append("workspace_id", workspaceId);
    }
    if (sheetName) {
        formData.append("sheet_name", sheetName);
    }

    const response = await api.post(
        "/upload",
        formData,
        {
            headers: {
                "Content-Type": "multipart/form-data"
            }
        }
    );

    return response.data;
};

export const getSchema = async (workspaceId) => {
    const response = await api.get(
        "/schema",
        workspaceId ? { params: { workspace_id: workspaceId } } : undefined
    );

    return response.data;
};

export const processQuery = async (query, { workspaceId, datasetId, preferredLanguage } = {}) => {
    const payload = { query };
    if (workspaceId) {
        payload.workspace_id = workspaceId;
    }
    if (datasetId) {
        payload.dataset_id = datasetId;
    }
    if (preferredLanguage) {
        payload.preferred_language = preferredLanguage;
    }

    const response = await api.post(
        "/query",
        payload
    );

    return response.data;
};

export const listWorkspaces = async () => {
    const response = await api.get("/workspaces");
    return response.data;
};

export const createWorkspace = async (name, workspaceId) => {
    const payload = { name };
    if (workspaceId) {
        payload.workspace_id = workspaceId;
    }
    const response = await api.post("/workspaces", payload);
    return response.data;
};

export const selectWorkspace = async (workspaceId) => {
    const response = await api.post(`/workspaces/${encodeURIComponent(workspaceId)}/select`);
    return response.data;
};

export const listDatasets = async (workspaceId) => {
    const response = await api.get(
        "/datasets",
        workspaceId ? { params: { workspace_id: workspaceId } } : undefined
    );
    return response.data;
};

export const deleteDataset = async (datasetId, workspaceId) => {
    const response = await api.delete(
        `/datasets/${encodeURIComponent(datasetId)}`,
        workspaceId ? { params: { workspace_id: workspaceId } } : undefined
    );
    return response.data;
};

export const getRelationships = async (workspaceId = "default") => {
    const response = await api.get(
        `/workspaces/${encodeURIComponent(workspaceId)}/relationships`
    );
    return response.data;
};

export const confirmRelationship = async (workspaceId = "default", relationshipId) => {
    const response = await api.post(
        `/workspaces/${encodeURIComponent(workspaceId)}/relationships/${encodeURIComponent(relationshipId)}/confirm`
    );
    return response.data;
};

export const rejectRelationship = async (workspaceId = "default", relationshipId) => {
    const response = await api.post(
        `/workspaces/${encodeURIComponent(workspaceId)}/relationships/${encodeURIComponent(relationshipId)}/reject`
    );
    return response.data;
};

export const createConversation = async (workspaceId = "default", title = null, preferredLanguage = null) => {
    const payload = {};
    if (title) payload.title = title;
    if (preferredLanguage) payload.preferred_language = preferredLanguage;
    const response = await api.post(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations`,
        payload
    );
    return response.data;
};

export const listConversations = async (workspaceId = "default", { limit = 50, offset = 0 } = {}) => {
    const response = await api.get(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations`,
        { params: { limit, offset } }
    );
    return response.data;
};

export const getConversation = async (workspaceId = "default", conversationId) => {
    const response = await api.get(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}`
    );
    return response.data;
};

export const getConversationState = async (workspaceId = "default", conversationId) => {
    const response = await api.get(
        `/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}/state`
    );
    return response.data;
};

export const sendConversationMessage = async (
    workspaceId = "default",
    conversationId,
    message,
    { datasetId, expectedRevision, idempotencyKey, preferredLanguage } = {}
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
        payload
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

export default api;