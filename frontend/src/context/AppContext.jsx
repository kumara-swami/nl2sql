import {
    createContext,
    useCallback,
    useContext,
    useEffect,
    useMemo,
    useRef,
    useState,
} from "react";
import {
    createWorkspace as apiCreateWorkspace,
    getHealth,
    getRelationships,
    getSchema,
    listConversations,
    listDatasets,
    listWorkspaces,
    normalizeApiError,
    selectWorkspace as apiSelectWorkspace,
} from "../services/api";

const AppContext = createContext(null);

const LANG_STORAGE_KEY = "nl2sql.preferred_language";
const WORKSPACE_STORAGE_KEY = "nl2sql.active_workspace_id";

export function AppProvider({ children }) {
    const [workspaces, setWorkspaces] = useState([]);
    const [activeWorkspaceId, setActiveWorkspaceId] = useState(null);
    const [workspacesLoading, setWorkspacesLoading] = useState(true);
    const [workspacesError, setWorkspacesError] = useState(null);

    // Strictly workspace-scoped state (cleared immediately on workspace switch)
    const [datasets, setDatasets] = useState([]);
    const [deletedDatasets, setDeletedDatasets] = useState([]);
    const [schemaData, setSchemaData] = useState(null);
    const [relationshipsData, setRelationshipsData] = useState(null);
    const [conversations, setConversations] = useState([]);
    const [workspaceLoading, setWorkspaceLoading] = useState(false);
    const [workspaceError, setWorkspaceError] = useState(null);
    const [schemaMissing, setSchemaMissing] = useState(false);

    // Preferred language (persisted safely in localStorage as UI preference only)
    const [preferredLanguage, setPreferredLanguageState] = useState(() => {
        try {
            return localStorage.getItem(LANG_STORAGE_KEY) || "";
        } catch {
            return "";
        }
    });

    // Backend & Ollama health (from GET /health)
    const [health, setHealth] = useState(null);
    const [healthStatus, setHealthStatus] = useState("loading"); // loading | online | degraded | offline
    const [healthError, setHealthError] = useState(null);

    // Toasts
    const [toasts, setToasts] = useState([]);
    const toastSeqRef = useRef(0);

    // Race-condition protection for workspace switching
    const workspaceSeqRef = useRef(0);
    const workspaceAbortRef = useRef(null);
    const activeWorkspaceIdRef = useRef(null);

    useEffect(() => {
        activeWorkspaceIdRef.current = activeWorkspaceId;
    }, [activeWorkspaceId]);

    const dismissToast = useCallback((id) => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
    }, []);

    const pushToast = useCallback(
        ({ title, message, tone = "info", duration = 4500 }) => {
            const id = ++toastSeqRef.current;
            setToasts((prev) => [...prev.slice(-3), { id, title, message, tone }]);
            if (duration > 0) {
                setTimeout(() => {
                    setToasts((prev) => prev.filter((t) => t.id !== id));
                }, duration);
            }
            return id;
        },
        []
    );

    const setPreferredLanguage = useCallback((lang) => {
        const next = lang || "";
        setPreferredLanguageState(next);
        try {
            localStorage.setItem(LANG_STORAGE_KEY, next);
        } catch {
            // ignore storage errors
        }
    }, []);

    const refreshHealth = useCallback(async () => {
        try {
            const data = await getHealth();
            setHealth(data);
            setHealthError(null);
            const ollamaOk = Boolean(data?.ollama?.connected && data?.ollama?.model_available);
            setHealthStatus(ollamaOk ? "online" : "degraded");
            return data;
        } catch (err) {
            const norm = normalizeApiError(err, "Unable to reach backend health endpoint.");
            setHealth(null);
            setHealthError(norm);
            setHealthStatus("offline");
            return null;
        }
    }, []);

    const clearScopedState = useCallback(() => {
        setDatasets([]);
        setDeletedDatasets([]);
        setSchemaData(null);
        setRelationshipsData(null);
        setConversations([]);
        setWorkspaceError(null);
        setSchemaMissing(false);
    }, []);

    const refreshWorkspaceData = useCallback(
        async (targetWsId, { clearFirst = false } = {}) => {
            const wsId = targetWsId || activeWorkspaceIdRef.current;
            if (!wsId) return;

            if (workspaceAbortRef.current) {
                workspaceAbortRef.current.abort();
            }
            const controller = new AbortController();
            workspaceAbortRef.current = controller;
            const seq = ++workspaceSeqRef.current;

            if (clearFirst) {
                clearScopedState();
            }
            setWorkspaceLoading(true);
            setWorkspaceError(null);

            try {
                const [dsRes, schemaRes, relRes, convRes] = await Promise.allSettled([
                    listDatasets(wsId, { includeDeleted: true, signal: controller.signal }),
                    getSchema(wsId, { signal: controller.signal }),
                    getRelationships(wsId, { includeStale: true, signal: controller.signal }),
                    listConversations(wsId, { limit: 100, offset: 0, signal: controller.signal }),
                ]);

                // Discard stale responses if another workspace switch occurred.
                if (seq !== workspaceSeqRef.current || controller.signal.aborted) {
                    return;
                }

                let firstHardError = null;

                if (dsRes.status === "fulfilled") {
                    const allDs = dsRes.value?.datasets || [];
                    setDatasets(allDs.filter((d) => d.status !== "deleted"));
                    setDeletedDatasets(allDs.filter((d) => d.status === "deleted"));
                } else {
                    const norm = normalizeApiError(dsRes.reason, "Failed to load datasets.");
                    if (!norm.canceled) {
                        setDatasets([]);
                        setDeletedDatasets([]);
                        firstHardError = firstHardError || norm;
                    }
                }

                if (schemaRes.status === "fulfilled") {
                    setSchemaData(schemaRes.value);
                    setSchemaMissing(false);
                } else {
                    const errStatus = schemaRes.reason?.response?.status;
                    if (errStatus === 404) {
                        setSchemaData(null);
                        setSchemaMissing(true);
                    } else {
                        const norm = normalizeApiError(schemaRes.reason, "Failed to load schema.");
                        if (!norm.canceled) {
                            setSchemaData(null);
                            setSchemaMissing(false);
                            firstHardError = firstHardError || norm;
                        }
                    }
                }

                if (relRes.status === "fulfilled") {
                    setRelationshipsData(relRes.value);
                } else {
                    const norm = normalizeApiError(relRes.reason, "Failed to load relationships.");
                    if (!norm.canceled) {
                        setRelationshipsData(null);
                    }
                }

                if (convRes.status === "fulfilled") {
                    setConversations(convRes.value?.conversations || []);
                } else {
                    const norm = normalizeApiError(convRes.reason, "Failed to load conversations.");
                    if (!norm.canceled) {
                        setConversations([]);
                    }
                }

                if (firstHardError) {
                    setWorkspaceError(firstHardError);
                }
            } finally {
                if (seq === workspaceSeqRef.current) {
                    setWorkspaceLoading(false);
                }
            }
        },
        [clearScopedState]
    );

    const refreshWorkspaces = useCallback(async () => {
        setWorkspacesLoading(true);
        setWorkspacesError(null);
        try {
            const data = await listWorkspaces();
            const items = data?.workspaces || [];
            setWorkspaces(items);

            let savedId = null;
            try {
                savedId = localStorage.getItem(WORKSPACE_STORAGE_KEY);
            } catch {
                savedId = null;
            }

            const backendActive = data?.active_workspace_id;
            const preferred =
                items.find((w) => w.workspace_id === savedId)?.workspace_id ||
                items.find((w) => w.workspace_id === backendActive)?.workspace_id ||
                items[0]?.workspace_id ||
                null;

            if (preferred) {
                const changed = preferred !== activeWorkspaceIdRef.current;
                setActiveWorkspaceId(preferred);
                try {
                    localStorage.setItem(WORKSPACE_STORAGE_KEY, preferred);
                } catch {
                    // ignore
                }
                await refreshWorkspaceData(preferred, { clearFirst: changed });
            } else {
                setActiveWorkspaceId(null);
                clearScopedState();
            }
            return items;
        } catch (err) {
            const norm = normalizeApiError(err, "Unable to load workspaces.");
            setWorkspacesError(norm);
            setWorkspaces([]);
            clearScopedState();
            return [];
        } finally {
            setWorkspacesLoading(false);
        }
    }, [clearScopedState, refreshWorkspaceData]);

    const switchWorkspace = useCallback(
        async (workspaceId) => {
            if (!workspaceId || workspaceId === activeWorkspaceIdRef.current) return true;
            // Immediately clear previous workspace state to guarantee zero cross-workspace leakage.
            clearScopedState();
            setActiveWorkspaceId(workspaceId);
            setWorkspaceLoading(true);
            try {
                await apiSelectWorkspace(workspaceId);
                try {
                    localStorage.setItem(WORKSPACE_STORAGE_KEY, workspaceId);
                } catch {
                    // ignore
                }
                await refreshWorkspaceData(workspaceId, { clearFirst: false });
                const wsObj = workspaces.find((w) => w.workspace_id === workspaceId);
                pushToast({
                    tone: "info",
                    title: "Workspace switched",
                    message: `Now viewing "${wsObj?.name || workspaceId}".`,
                });
                return true;
            } catch (err) {
                const norm = normalizeApiError(err, "Failed to switch workspace.");
                setWorkspaceError(norm);
                setWorkspaceLoading(false);
                pushToast({
                    tone: "danger",
                    title: norm.title,
                    message: norm.message,
                });
                return false;
            }
        },
        [clearScopedState, pushToast, refreshWorkspaceData, workspaces]
    );

    const createWorkspace = useCallback(
        async (name, workspaceId = null, { autoSelect = true } = {}) => {
            const res = await apiCreateWorkspace(name, workspaceId);
            const ws = res?.workspace;
            const listData = await listWorkspaces();
            setWorkspaces(listData?.workspaces || []);
            if (autoSelect && ws?.workspace_id) {
                clearScopedState();
                setActiveWorkspaceId(ws.workspace_id);
                try {
                    localStorage.setItem(WORKSPACE_STORAGE_KEY, ws.workspace_id);
                } catch {
                    // ignore
                }
                await apiSelectWorkspace(ws.workspace_id);
                await refreshWorkspaceData(ws.workspace_id, { clearFirst: false });
            }
            pushToast({
                tone: "success",
                title: "Workspace created",
                message: `Workspace "${ws?.name || name}" is ready.`,
            });
            return ws;
        },
        [clearScopedState, pushToast, refreshWorkspaceData]
    );

    useEffect(() => {
        let active = true;
        const bootstrap = async () => {
            try {
                const data = await getHealth();
                if (!active) return;
                setHealth(data);
                setHealthError(null);
                const ollamaOk = Boolean(data?.ollama?.connected && data?.ollama?.model_available);
                setHealthStatus(ollamaOk ? "online" : "degraded");
            } catch (err) {
                if (!active) return;
                const norm = normalizeApiError(err, "Unable to reach backend health endpoint.");
                setHealth(null);
                setHealthError(norm);
                setHealthStatus("offline");
            }
        };
        bootstrap();
        Promise.resolve().then(() => {
            if (active) refreshWorkspaces();
        });
        return () => {
            active = false;
            workspaceAbortRef.current?.abort();
        };
    }, [refreshWorkspaces]);

    const activeWorkspace = useMemo(
        () => workspaces.find((w) => w.workspace_id === activeWorkspaceId) || null,
        [workspaces, activeWorkspaceId]
    );

    const value = useMemo(
        () => ({
            workspaces,
            activeWorkspace,
            activeWorkspaceId,
            workspacesLoading,
            workspacesError,
            datasets,
            deletedDatasets,
            schemaData,
            relationshipsData,
            conversations,
            workspaceLoading,
            workspaceError,
            schemaMissing,
            preferredLanguage,
            setPreferredLanguage,
            health,
            healthStatus,
            healthError,
            refreshHealth,
            refreshWorkspaces,
            refreshWorkspaceData,
            switchWorkspace,
            createWorkspace,
            toasts,
            pushToast,
            dismissToast,
        }),
        [
            workspaces,
            activeWorkspace,
            activeWorkspaceId,
            workspacesLoading,
            workspacesError,
            datasets,
            deletedDatasets,
            schemaData,
            relationshipsData,
            conversations,
            workspaceLoading,
            workspaceError,
            schemaMissing,
            preferredLanguage,
            setPreferredLanguage,
            health,
            healthStatus,
            healthError,
            refreshHealth,
            refreshWorkspaces,
            refreshWorkspaceData,
            switchWorkspace,
            createWorkspace,
            toasts,
            pushToast,
            dismissToast,
        ]
    );

    return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useApp() {
    const ctx = useContext(AppContext);
    if (!ctx) {
        throw new Error("useApp must be used inside AppProvider");
    }
    return ctx;
}
