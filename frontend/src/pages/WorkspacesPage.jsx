import { useEffect, useState } from "react";
import { IconCheck, IconInfo, IconPlus, IconRefresh, IconWorkspace } from "../components/Icons";
import Badge from "../components/ui/Badge";
import Button from "../components/ui/Button";
import EmptyState from "../components/ui/EmptyState";
import ErrorBanner from "../components/ui/ErrorBanner";
import LoadingState from "../components/ui/LoadingState";
import Modal from "../components/ui/Modal";
import PageHeader from "../components/ui/PageHeader";
import { useApp } from "../context/AppContext";
import { getWorkspaceDetails, normalizeApiError } from "../services/api";
import { formatDateTime } from "../utils/formatters";

export default function WorkspacesPage({ onNavigate }) {
    const {
        workspaces,
        activeWorkspaceId,
        workspacesLoading,
        workspacesError,
        refreshWorkspaces,
        switchWorkspace,
        createWorkspace,
    } = useApp();

    const [createOpen, setCreateOpen] = useState(false);
    const [newName, setNewName] = useState("");
    const [newId, setNewId] = useState("");
    const [creating, setCreating] = useState(false);
    const [createError, setCreateError] = useState(null);

    const [detailWsId, setDetailWsId] = useState(null);
    const [detailData, setDetailData] = useState(null);
    const [detailLoading, setDetailLoading] = useState(false);
    const [detailError, setDetailError] = useState(null);

    useEffect(() => {
        const target = detailWsId || activeWorkspaceId;
        if (!target) return undefined;
        let cancelled = false;
        const load = async () => {
            setDetailLoading(true);
            setDetailError(null);
            try {
                const res = await getWorkspaceDetails(target);
                if (!cancelled) setDetailData(res);
            } catch (err) {
                if (!cancelled) setDetailError(normalizeApiError(err, "Failed to load workspace details."));
            } finally {
                if (!cancelled) setDetailLoading(false);
            }
        };
        load();
        return () => {
            cancelled = true;
        };
    }, [activeWorkspaceId, detailWsId]);

    const handleCreate = async (e) => {
        e.preventDefault();
        if (!newName.trim()) {
            setCreateError({ title: "Validation Error", message: "Workspace name is required." });
            return;
        }
        if (newId.trim() && !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(newId.trim())) {
            setCreateError({
                title: "Invalid Workspace ID",
                message: "Use 1–64 alphanumeric characters, hyphens (-), or underscores (_).",
            });
            return;
        }
        setCreating(true);
        setCreateError(null);
        try {
            const ws = await createWorkspace(newName.trim(), newId.trim() || null, { autoSelect: true });
            setDetailWsId(ws?.workspace_id || null);
            setNewName("");
            setNewId("");
            setCreateOpen(false);
        } catch (err) {
            setCreateError(normalizeApiError(err, "Failed to create workspace."));
        } finally {
            setCreating(false);
        }
    };

    const handleSelect = async (wsId) => {
        setDetailWsId(wsId);
        await switchWorkspace(wsId);
    };

    return (
        <div className="stack-6">
            <PageHeader
                breadcrumbs={[{ label: "Home", href: "#/" }, { label: "Workspaces" }]}
                title="Workspaces"
                description="Each workspace maintains an isolated SQLite database, schema, relationships, and conversation history."
                actions={
                    <>
                        <Button variant="secondary" onClick={refreshWorkspaces} disabled={workspacesLoading}>
                            <IconRefresh size={15} />
                            Refresh
                        </Button>
                        <Button variant="primary" onClick={() => setCreateOpen(true)}>
                            <IconPlus size={15} />
                            Create Workspace
                        </Button>
                    </>
                }
            />

            {workspacesError && <ErrorBanner error={workspacesError} />}

            <div className="grid-asymmetric">
                <section className="card">
                    <div className="card-header">
                        <div>
                            <h2 className="card-title">Available Workspaces</h2>
                            <p className="card-subtitle">
                                {workspaces.length} workspace{workspaces.length === 1 ? "" : "s"} registered
                            </p>
                        </div>
                    </div>

                    {workspacesLoading ? (
                        <LoadingState label="Loading workspaces…" rows={4} />
                    ) : workspaces.length === 0 ? (
                        <EmptyState
                            icon={<IconWorkspace size={22} />}
                            title="No workspaces found"
                            description="Create a workspace to isolate datasets and SQL queries."
                            action={
                                <Button variant="primary" onClick={() => setCreateOpen(true)}>
                                    <IconPlus size={15} /> Create Workspace
                                </Button>
                            }
                        />
                    ) : (
                        <div className="stack-3">
                            {workspaces.map((ws) => {
                                const isActive = ws.workspace_id === activeWorkspaceId;
                                return (
                                    <div
                                        key={ws.workspace_id}
                                        className="rel-card"
                                        style={{
                                            borderColor: isActive ? "var(--color-primary-500)" : undefined,
                                            background: isActive ? "var(--color-primary-50)" : undefined,
                                        }}
                                    >
                                        <div className="flex-between flex-wrap">
                                            <div style={{ minWidth: 0 }}>
                                                <div className="flex-row flex-wrap">
                                                    <span className="font-semibold">{ws.name}</span>
                                                    {isActive ? (
                                                        <Badge tone="primary">
                                                            <IconCheck size={11} /> Active
                                                        </Badge>
                                                    ) : (
                                                        <Badge tone="neutral">{ws.status || "active"}</Badge>
                                                    )}
                                                </div>
                                                <div className="text-xs text-subtle" style={{ marginTop: 4 }}>
                                                    ID: <code>{ws.workspace_id}</code> · Updated {formatDateTime(ws.updated_at || ws.created_at)}
                                                </div>
                                            </div>
                                            <div className="flex-row">
                                                <Button
                                                    size="sm"
                                                    variant="secondary"
                                                    onClick={() => setDetailWsId(ws.workspace_id)}
                                                >
                                                    Details
                                                </Button>
                                                <Button
                                                    size="sm"
                                                    variant={isActive ? "secondary" : "primary"}
                                                    disabled={isActive}
                                                    onClick={() => handleSelect(ws.workspace_id)}
                                                >
                                                    {isActive ? "Selected" : "Switch To"}
                                                </Button>
                                            </div>
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </section>

                {/* Workspace Detail Panel */}
                <section className="card">
                    <div className="card-header">
                        <div>
                            <h2 className="card-title">Workspace Details</h2>
                            <p className="card-subtitle">
                                Live response from <code>GET /workspaces/{"{id}"}</code>
                            </p>
                        </div>
                    </div>

                    {detailLoading ? (
                        <LoadingState label="Loading workspace details…" rows={4} />
                    ) : detailError ? (
                        <ErrorBanner error={detailError} />
                    ) : !detailData ? (
                        <EmptyState
                            icon={<IconInfo size={22} />}
                            title="Select a workspace"
                            description="Choose a workspace to inspect its tables and registry consistency."
                        />
                    ) : (
                        <div className="stack-4">
                            <div>
                                <div className="font-semibold" style={{ fontSize: "1.05rem" }}>
                                    {detailData.workspace?.name}
                                </div>
                                <div className="text-xs text-subtle font-mono" style={{ marginTop: 2 }}>
                                    {detailData.workspace?.workspace_id}
                                </div>
                            </div>

                            <div className="grid-2" style={{ gap: 12 }}>
                                <div style={{ background: "var(--color-bg-subtle)", padding: 12, borderRadius: 8 }}>
                                    <div className="text-xs text-subtle font-semibold">Datasets</div>
                                    <div className="font-semibold" style={{ fontSize: "1.25rem", marginTop: 2 }}>
                                        {(detailData.datasets || []).length}
                                    </div>
                                </div>
                                <div style={{ background: "var(--color-bg-subtle)", padding: 12, borderRadius: 8 }}>
                                    <div className="text-xs text-subtle font-semibold">Tables</div>
                                    <div className="font-semibold" style={{ fontSize: "1.25rem", marginTop: 2 }}>
                                        {(detailData.tables || []).length}
                                    </div>
                                </div>
                            </div>

                            <div className="stack-2 text-sm">
                                <div className="flex-between">
                                    <span className="text-muted">Status</span>
                                    <Badge tone="success">{detailData.workspace?.status || "active"}</Badge>
                                </div>
                                <div className="flex-between">
                                    <span className="text-muted">Consistency Check</span>
                                    <Badge tone={detailData.consistency?.ok ? "success" : "danger"}>
                                        {detailData.consistency?.ok ? "Consistent" : "Drift Detected"}
                                    </Badge>
                                </div>
                                <div className="flex-between">
                                    <span className="text-muted">Created</span>
                                    <span className="text-xs">{formatDateTime(detailData.workspace?.created_at)}</span>
                                </div>
                            </div>

                            {!detailData.consistency?.ok && (
                                <ErrorBanner
                                    tone="warning"
                                    title="Registry Consistency Warning"
                                    message={`Missing tables: ${(detailData.consistency?.missing_tables || []).join(", ") || "none"}. Unregistered tables: ${(detailData.consistency?.unregistered_tables || []).join(", ") || "none"}.`}
                                />
                            )}

                            {(detailData.tables || []).length > 0 && (
                                <div>
                                    <div className="text-xs font-semibold text-subtle" style={{ marginBottom: 6, textTransform: "uppercase" }}>
                                        Registered Tables
                                    </div>
                                    <div className="flex-row flex-wrap">
                                        {detailData.tables.map((t) => (
                                            <Badge key={t} tone="neutral">
                                                <code>{t}</code>
                                            </Badge>
                                        ))}
                                    </div>
                                </div>
                            )}

                            {detailData.workspace?.workspace_id === activeWorkspaceId && (
                                <div className="flex-row flex-wrap">
                                    <Button size="sm" variant="secondary" onClick={() => onNavigate("#/datasets")}>
                                        Manage Datasets
                                    </Button>
                                    <Button size="sm" variant="primary" onClick={() => onNavigate("#/assistant")}>
                                        Open Assistant
                                    </Button>
                                </div>
                            )}
                        </div>
                    )}
                </section>
            </div>

            <div className="alert alert-info" role="note">
                <IconInfo size={18} style={{ flexShrink: 0, marginTop: 2 }} />
                <div className="alert-body text-sm">
                    <strong>Backend limitation:</strong> Workspace deletion and deactivation endpoints are not implemented in the backend API. Existing workspaces remain preserved for auditability and data isolation.
                </div>
            </div>

            <Modal
                open={createOpen}
                onClose={() => !creating && setCreateOpen(false)}
                title="Create New Workspace"
                footer={
                    <>
                        <Button variant="secondary" onClick={() => setCreateOpen(false)} disabled={creating}>
                            Cancel
                        </Button>
                        <Button variant="primary" type="submit" form="create-workspace-form" disabled={creating}>
                            {creating ? "Creating…" : "Create Workspace"}
                        </Button>
                    </>
                }
            >
                <form id="create-workspace-form" className="stack-4" onSubmit={handleCreate}>
                    {createError && <ErrorBanner error={createError} onDismiss={() => setCreateError(null)} />}
                    <div className="form-field">
                        <label htmlFor="ws-name" className="form-label">Workspace Name</label>
                        <input
                            id="ws-name"
                            type="text"
                            className="input"
                            placeholder="e.g., Retail Sales Q4 Analysis"
                            value={newName}
                            onChange={(e) => setNewName(e.target.value)}
                            required
                            maxLength={120}
                            disabled={creating}
                        />
                    </div>
                    <div className="form-field">
                        <label htmlFor="ws-id" className="form-label">
                            Workspace ID <span className="text-subtle font-medium">(optional)</span>
                        </label>
                        <input
                            id="ws-id"
                            type="text"
                            className="input font-mono"
                            placeholder="e.g., retail_q4"
                            value={newId}
                            onChange={(e) => setNewId(e.target.value)}
                            maxLength={64}
                            disabled={creating}
                        />
                        <span className="form-hint">
                            1–64 alphanumeric characters, hyphens (-), or underscores (_). Auto-generated if left blank.
                        </span>
                    </div>
                </form>
            </Modal>
        </div>
    );
}
