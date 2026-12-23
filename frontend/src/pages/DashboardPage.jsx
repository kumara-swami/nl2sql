import { useState } from "react";
import DatasetUploadModal from "../components/DatasetUploadModal";
import {
    IconArrowRight,
    IconAssistant,
    IconDataset,
    IconRefresh,
    IconSchema,
    IconUpload,
    IconWorkspace,
} from "../components/Icons";
import Badge from "../components/ui/Badge";
import Button from "../components/ui/Button";
import EmptyState from "../components/ui/EmptyState";
import ErrorBanner from "../components/ui/ErrorBanner";
import LoadingState from "../components/ui/LoadingState";
import PageHeader from "../components/ui/PageHeader";
import { useApp } from "../context/AppContext";
import { formatDateTime, truncateText } from "../utils/formatters";

export default function DashboardPage({ onNavigate }) {
    const {
        activeWorkspace,
        activeWorkspaceId,
        datasets,
        schemaData,
        relationshipsData,
        conversations,
        workspaceLoading,
        workspaceError,
        workspacesError,
        health,
        healthStatus,
        refreshWorkspaceData,
        refreshHealth,
        pushToast,
    } = useApp();

    const [uploadOpen, setUploadOpen] = useState(false);

    const tables = schemaData?.tables || [];
    const totalColumns = tables.reduce(
        (sum, t) => sum + (schemaData?.schema?.[t]?.columns?.length || 0),
        0
    );
    const totalRows = datasets.reduce(
        (sum, d) => sum + (typeof d.row_count === "number" ? d.row_count : 0),
        0
    );
    const confirmedRelCount =
        (relationshipsData?.declared?.length || 0) + (relationshipsData?.confirmed?.length || 0);
    const suggestedRelCount = relationshipsData?.suggested?.length || 0;
    const staleRelCount = relationshipsData?.stale?.length || 0;

    const recentDatasets = [...datasets].slice(0, 5);
    const recentConversations = [...conversations].slice(0, 5);

    const handleUploaded = async () => {
        await refreshWorkspaceData(activeWorkspaceId);
        pushToast({
            tone: "success",
            title: "Workspace updated",
            message: "Datasets and schema have been refreshed.",
        });
    };

    return (
        <div className="stack-6">
            <PageHeader
                breadcrumbs={[{ label: "Home", href: "#/" }, { label: "Dashboard" }]}
                title="Dashboard"
                description={
                    activeWorkspace
                        ? `Overview of workspace "${activeWorkspace.name}" using live backend metadata.`
                        : "Select or create a workspace to inspect datasets, schemas, and conversations."
                }
                actions={
                    <>
                        <Button
                            variant="secondary"
                            onClick={() => {
                                refreshHealth();
                                refreshWorkspaceData(activeWorkspaceId);
                            }}
                            disabled={workspaceLoading}
                        >
                            <IconRefresh size={15} />
                            Refresh
                        </Button>
                        <Button
                            variant="secondary"
                            onClick={() => setUploadOpen(true)}
                            disabled={!activeWorkspaceId}
                        >
                            <IconUpload size={15} />
                            Upload Dataset
                        </Button>
                        <Button variant="primary" onClick={() => onNavigate("#/assistant")}>
                            <IconAssistant size={15} />
                            Open SQL Assistant
                        </Button>
                    </>
                }
            />

            {(workspacesError || workspaceError) && (
                <ErrorBanner
                    error={workspacesError || workspaceError}
                    action={
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => refreshWorkspaceData(activeWorkspaceId)}
                        >
                            Retry
                        </Button>
                    }
                />
            )}

            {healthStatus === "degraded" && (
                <ErrorBanner
                    tone="warning"
                    error={{
                        title: "Ollama LLM Service Not Ready",
                        message: `The FastAPI backend is reachable, but ${health?.ollama?.model || "qwen2.5:1.5b"} is not currently available. Dataset, workspace, and schema operations still work normally.`,
                        technical: health?.ollama?.error || "Unable to reach http://localhost:11434/api/tags",
                    }}
                    action={
                        <Button size="sm" variant="secondary" onClick={() => onNavigate("#/settings")}>
                            View Status
                        </Button>
                    }
                />
            )}

            {/* KPI Summary Row — Strictly backend-sourced counts */}
            <div className="grid-stats">
                <div className="metric-card">
                    <div className="metric-card-top">
                        <span className="metric-label">Active Workspace</span>
                        <span className="metric-icon"><IconWorkspace size={17} /></span>
                    </div>
                    <div className="metric-value" style={{ fontSize: "1.25rem" }}>
                        {activeWorkspace?.name || activeWorkspaceId || "—"}
                    </div>
                    <div className="metric-meta font-mono">
                        ID: {activeWorkspaceId || "none"}
                    </div>
                </div>

                <div className="metric-card">
                    <div className="metric-card-top">
                        <span className="metric-label">Active Datasets</span>
                        <span className="metric-icon"><IconDataset size={17} /></span>
                    </div>
                    <div className="metric-value">
                        {workspaceLoading ? "—" : datasets.length.toLocaleString()}
                    </div>
                    <div className="metric-meta">
                        {datasets.length > 0
                            ? `${totalRows.toLocaleString()} total registered rows`
                            : "No datasets uploaded yet"}
                    </div>
                </div>

                <div className="metric-card">
                    <div className="metric-card-top">
                        <span className="metric-label">Schema Tables</span>
                        <span className="metric-icon"><IconSchema size={17} /></span>
                    </div>
                    <div className="metric-value">
                        {workspaceLoading ? "—" : tables.length.toLocaleString()}
                    </div>
                    <div className="metric-meta">
                        {tables.length > 0
                            ? `${totalColumns} columns · ${confirmedRelCount} approved link(s)`
                            : "Upload data to inspect schema"}
                    </div>
                </div>

                <div className="metric-card">
                    <div className="metric-card-top">
                        <span className="metric-label">Conversations</span>
                        <span className="metric-icon"><IconAssistant size={17} /></span>
                    </div>
                    <div className="metric-value">
                        {workspaceLoading ? "—" : conversations.length.toLocaleString()}
                    </div>
                    <div className="metric-meta">
                        {suggestedRelCount + staleRelCount > 0
                            ? `${suggestedRelCount} suggested · ${staleRelCount} stale rel(s)`
                            : "Persisted in backend registry"}
                    </div>
                </div>
            </div>

            {workspaceLoading && !datasets.length && !conversations.length ? (
                <div className="card">
                    <LoadingState label="Loading workspace overview…" />
                </div>
            ) : (
                <div className="grid-asymmetric">
                    {/* Recent Datasets */}
                    <section className="card">
                        <div className="card-header">
                            <div>
                                <h2 className="card-title">Recent Datasets</h2>
                                <p className="card-subtitle">Active datasets registered in this workspace</p>
                            </div>
                            <Button size="sm" variant="ghost" onClick={() => onNavigate("#/datasets")}>
                                View all <IconArrowRight size={14} />
                            </Button>
                        </div>

                        {recentDatasets.length === 0 ? (
                            <EmptyState
                                icon={<IconDataset size={22} />}
                                title="No datasets in this workspace"
                                description="Upload a CSV, XLSX, or XLS file to create a queryable SQLite table."
                                action={
                                    <Button variant="primary" size="sm" onClick={() => setUploadOpen(true)}>
                                        <IconUpload size={14} /> Upload Dataset
                                    </Button>
                                }
                            />
                        ) : (
                            <div>
                                {recentDatasets.map((ds) => (
                                    <div key={ds.dataset_id} className="list-row">
                                        <div style={{ minWidth: 0 }}>
                                            <div className="font-semibold text-sm truncate">
                                                {ds.original_filename || ds.table_name}
                                            </div>
                                            <div className="text-xs text-subtle">
                                                Table <code>{ds.table_name}</code> ·{" "}
                                                {typeof ds.row_count === "number" ? `${ds.row_count.toLocaleString()} rows` : "rows N/A"} ·{" "}
                                                {typeof ds.column_count === "number" ? `${ds.column_count} cols` : "cols N/A"}
                                            </div>
                                        </div>
                                        <div className="flex-row" style={{ flexShrink: 0 }}>
                                            <Badge tone="neutral">{String(ds.file_format || "").toUpperCase() || "FILE"}</Badge>
                                            <Button
                                                size="sm"
                                                variant="secondary"
                                                onClick={() => onNavigate(`#/datasets/${encodeURIComponent(ds.dataset_id)}`)}
                                            >
                                                Inspect
                                            </Button>
                                        </div>
                                    </div>
                                ))}
                            </div>
                        )}
                    </section>

                    {/* Recent Conversations */}
                    <section className="card">
                        <div className="card-header">
                            <div>
                                <h2 className="card-title">Recent Conversations</h2>
                                <p className="card-subtitle">Saved threads in this workspace</p>
                            </div>
                            <Button size="sm" variant="ghost" onClick={() => onNavigate("#/history")}>
                                History <IconArrowRight size={14} />
                            </Button>
                        </div>

                        {recentConversations.length === 0 ? (
                            <EmptyState
                                icon={<IconAssistant size={22} />}
                                title="No conversations yet"
                                description="Start a multilingual English or Telugu SQL conversation."
                                action={
                                    <Button variant="primary" size="sm" onClick={() => onNavigate("#/assistant")}>
                                        Start Conversation
                                    </Button>
                                }
                            />
                        ) : (
                            <div>
                                {recentConversations.map((conv) => (
                                    <div key={conv.conversation_id} className="list-row">
                                        <div style={{ minWidth: 0 }}>
                                            <div className="font-semibold text-sm truncate">
                                                {truncateText(conv.title || conv.conversation_id, 44)}
                                            </div>
                                            <div className="text-xs text-subtle">
                                                Rev {conv.current_revision ?? 0} · {formatDateTime(conv.last_activity_at || conv.updated_at)}
                                            </div>
                                        </div>
                                        <Button
                                            size="sm"
                                            variant="secondary"
                                            onClick={() =>
                                                onNavigate(`#/assistant?conversation=${encodeURIComponent(conv.conversation_id)}`)
                                            }
                                        >
                                            Open
                                        </Button>
                                    </div>
                                ))}
                            </div>
                        )}
                    </section>
                </div>
            )}

            {/* Schema & Relationship Summary */}
            <section className="card">
                <div className="card-header">
                    <div>
                        <h2 className="card-title">Schema & Relationship Readiness</h2>
                        <p className="card-subtitle">
                            Live metadata from <code>GET /schema</code> and <code>GET /workspaces/{"{id}"}/relationships</code>
                        </p>
                    </div>
                    <Button size="sm" variant="secondary" onClick={() => onNavigate("#/schema")}>
                        Open Schema Manager
                    </Button>
                </div>

                {tables.length === 0 ? (
                    <p className="text-sm text-muted">
                        No schema tables are available in this workspace yet. Upload a dataset to trigger dynamic schema extraction and relationship discovery.
                    </p>
                ) : (
                    <div className="stack-4">
                        <div className="flex-row flex-wrap">
                            <Badge tone="success">{relationshipsData?.declared?.length || 0} Declared FK</Badge>
                            <Badge tone="info">{relationshipsData?.confirmed?.length || 0} Confirmed</Badge>
                            <Badge tone="warning">{suggestedRelCount} Suggested (unconfirmed)</Badge>
                            <Badge tone="danger">{staleRelCount} Stale</Badge>
                            <Badge tone="neutral">{relationshipsData?.rejected?.length || 0} Rejected</Badge>
                        </div>
                        <div className="flex-row flex-wrap" style={{ gap: 8 }}>
                            {tables.map((tbl) => {
                                const info = schemaData?.schema?.[tbl] || {};
                                return (
                                    <button
                                        key={tbl}
                                        type="button"
                                        className="quick-prompt-chip"
                                        onClick={() => onNavigate("#/schema")}
                                    >
                                        <code style={{ fontWeight: 600 }}>{tbl}</code>{" "}
                                        <span className="text-subtle">
                                            ({info.columns?.length || 0} cols, {info.row_count?.toLocaleString?.() ?? "—"} rows)
                                        </span>
                                    </button>
                                );
                            })}
                        </div>
                    </div>
                )}
            </section>

            <DatasetUploadModal
                open={uploadOpen}
                onClose={() => setUploadOpen(false)}
                workspaceId={activeWorkspaceId}
                workspaceName={activeWorkspace?.name}
                onUploaded={handleUploaded}
            />
        </div>
    );
}
