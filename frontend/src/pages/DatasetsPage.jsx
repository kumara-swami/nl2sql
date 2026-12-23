import { useMemo, useState } from "react";
import DatasetUploadModal from "../components/DatasetUploadModal";
import {
    IconDataset,
    IconEye,
    IconRefresh,
    IconRestore,
    IconSchema,
    IconSearch,
    IconTrash,
    IconUpload,
} from "../components/Icons";
import Badge from "../components/ui/Badge";
import Button from "../components/ui/Button";
import EmptyState from "../components/ui/EmptyState";
import ErrorBanner from "../components/ui/ErrorBanner";
import LoadingState from "../components/ui/LoadingState";
import Modal from "../components/ui/Modal";
import PageHeader from "../components/ui/PageHeader";
import { useApp } from "../context/AppContext";
import { deleteDataset, normalizeApiError, restoreDataset } from "../services/api";
import { DATASET_LIMITS } from "../utils/constants";
import { formatDateTime } from "../utils/formatters";

export default function DatasetsPage({ onNavigate }) {
    const {
        activeWorkspace,
        activeWorkspaceId,
        datasets,
        deletedDatasets,
        workspaceLoading,
        workspaceError,
        refreshWorkspaceData,
        pushToast,
    } = useApp();

    const [uploadOpen, setUploadOpen] = useState(false);
    const [tab, setTab] = useState("active");
    const [search, setSearch] = useState("");
    const [confirmDelete, setConfirmDelete] = useState(null);
    const [actionBusyId, setActionBusyId] = useState(null);
    const [actionError, setActionError] = useState(null);

    const list = tab === "deleted" ? deletedDatasets : datasets;
    const filtered = useMemo(() => {
        const q = search.trim().toLowerCase();
        if (!q) return list;
        return list.filter(
            (d) =>
                (d.original_filename || "").toLowerCase().includes(q) ||
                (d.table_name || "").toLowerCase().includes(q) ||
                (d.dataset_id || "").toLowerCase().includes(q)
        );
    }, [list, search]);

    const handleDelete = async () => {
        if (!confirmDelete) return;
        setActionBusyId(confirmDelete.dataset_id);
        setActionError(null);
        try {
            await deleteDataset(confirmDelete.dataset_id, activeWorkspaceId);
            setConfirmDelete(null);
            await refreshWorkspaceData(activeWorkspaceId);
            pushToast({
                tone: "success",
                title: "Dataset soft-deleted",
                message: `"${confirmDelete.original_filename || confirmDelete.table_name}" can be restored from the Deleted tab.`,
            });
        } catch (err) {
            setActionError(normalizeApiError(err, "Failed to delete dataset."));
        } finally {
            setActionBusyId(null);
        }
    };

    const handleRestore = async (ds) => {
        setActionBusyId(ds.dataset_id);
        setActionError(null);
        try {
            await restoreDataset(ds.dataset_id, activeWorkspaceId);
            await refreshWorkspaceData(activeWorkspaceId);
            pushToast({
                tone: "success",
                title: "Dataset restored",
                message: `"${ds.original_filename || ds.table_name}" is active again.`,
            });
        } catch (err) {
            setActionError(normalizeApiError(err, "Failed to restore dataset."));
        } finally {
            setActionBusyId(null);
        }
    };

    return (
        <div className="stack-6">
            <PageHeader
                breadcrumbs={[{ label: "Home", href: "#/" }, { label: "Datasets" }]}
                title="Datasets"
                description={`Manage datasets in workspace "${activeWorkspace?.name || activeWorkspaceId || "—"}". Limits: CSV/XLSX/XLS, ${DATASET_LIMITS.maxUploadMB} MB, ${DATASET_LIMITS.maxRows.toLocaleString()} rows, ${DATASET_LIMITS.maxColumns} cols.`}
                actions={
                    <>
                        <Button
                            variant="secondary"
                            onClick={() => refreshWorkspaceData(activeWorkspaceId)}
                            disabled={workspaceLoading}
                        >
                            <IconRefresh size={15} />
                            Refresh
                        </Button>
                        <Button
                            variant="primary"
                            onClick={() => setUploadOpen(true)}
                            disabled={!activeWorkspaceId}
                        >
                            <IconUpload size={15} />
                            Upload Dataset
                        </Button>
                    </>
                }
            />

            {(workspaceError || actionError) && (
                <ErrorBanner
                    error={actionError || workspaceError}
                    onDismiss={() => setActionError(null)}
                />
            )}

            <section className="card">
                <div className="tabs" role="tablist" aria-label="Dataset status filter">
                    <button
                        type="button"
                        role="tab"
                        aria-selected={tab === "active"}
                        className={`tab-btn ${tab === "active" ? "active" : ""}`}
                        onClick={() => setTab("active")}
                    >
                        Active Datasets
                        <Badge tone="neutral">{datasets.length}</Badge>
                    </button>
                    <button
                        type="button"
                        role="tab"
                        aria-selected={tab === "deleted"}
                        className={`tab-btn ${tab === "deleted" ? "active" : ""}`}
                        onClick={() => setTab("deleted")}
                    >
                        Soft-Deleted
                        <Badge tone="neutral">{deletedDatasets.length}</Badge>
                    </button>
                </div>

                <div className="flex-between flex-wrap" style={{ marginBottom: 16 }}>
                    <div style={{ position: "relative", width: "min(340px, 100%)" }}>
                        <IconSearch
                            size={15}
                            style={{
                                position: "absolute",
                                left: 10,
                                top: "50%",
                                transform: "translateY(-50%)",
                                color: "var(--color-text-subtle)",
                            }}
                        />
                        <input
                            type="search"
                            className="input"
                            style={{ paddingLeft: 32 }}
                            placeholder="Filter by filename or table name…"
                            aria-label="Filter datasets"
                            value={search}
                            onChange={(e) => setSearch(e.target.value)}
                        />
                    </div>
                    <span className="text-xs text-muted">
                        Showing {filtered.length} of {list.length} dataset(s)
                    </span>
                </div>

                {workspaceLoading && !list.length ? (
                    <LoadingState label="Loading datasets…" rows={4} />
                ) : filtered.length === 0 ? (
                    <EmptyState
                        icon={<IconDataset size={22} />}
                        title={
                            tab === "deleted"
                                ? "No soft-deleted datasets"
                                : search
                                    ? "No datasets match your filter"
                                    : "No datasets uploaded yet"
                        }
                        description={
                            tab === "deleted"
                                ? "Datasets removed using soft-delete appear here and can be restored."
                                : "Upload a CSV, XLSX, or XLS file to begin querying with natural language."
                        }
                        action={
                            tab === "active" && !search ? (
                                <Button variant="primary" onClick={() => setUploadOpen(true)}>
                                    <IconUpload size={15} /> Upload Dataset
                                </Button>
                            ) : null
                        }
                    />
                ) : (
                    <div className="table-wrap">
                        <table className="data-table">
                            <thead>
                                <tr>
                                    <th scope="col">Dataset / File</th>
                                    <th scope="col">SQLite Table</th>
                                    <th scope="col">Format</th>
                                    <th scope="col" className="num">Rows</th>
                                    <th scope="col" className="num">Cols</th>
                                    <th scope="col">Status</th>
                                    <th scope="col">Uploaded</th>
                                    <th scope="col">Actions</th>
                                </tr>
                            </thead>
                            <tbody>
                                {filtered.map((ds) => (
                                    <tr key={ds.dataset_id}>
                                        <td>
                                            <div className="font-semibold">
                                                {ds.original_filename || ds.table_name}
                                            </div>
                                            <div className="text-xs text-subtle font-mono">
                                                {ds.dataset_id}
                                            </div>
                                        </td>
                                        <td>
                                            <code>{ds.table_name}</code>
                                            {ds.selected_sheet && (
                                                <div className="text-xs text-subtle">
                                                    Sheet: {ds.selected_sheet}
                                                </div>
                                            )}
                                        </td>
                                        <td>
                                            <Badge tone="neutral">
                                                {String(ds.file_format || "—").toUpperCase()}
                                            </Badge>
                                        </td>
                                        <td className="num">
                                            {typeof ds.row_count === "number"
                                                ? ds.row_count.toLocaleString()
                                                : "—"}
                                        </td>
                                        <td className="num">
                                            {typeof ds.column_count === "number"
                                                ? ds.column_count.toLocaleString()
                                                : "—"}
                                        </td>
                                        <td>
                                            <Badge tone={ds.status === "deleted" ? "danger" : "success"}>
                                                {ds.status || "active"}
                                            </Badge>
                                        </td>
                                        <td className="text-xs text-muted" style={{ whiteSpace: "nowrap" }}>
                                            {formatDateTime(ds.uploaded_at)}
                                        </td>
                                        <td>
                                            <div className="flex-row" style={{ gap: 6 }}>
                                                <Button
                                                    size="sm"
                                                    variant="secondary"
                                                    onClick={() =>
                                                        onNavigate(`#/datasets/${encodeURIComponent(ds.dataset_id)}`)
                                                    }
                                                >
                                                    <IconEye size={13} /> View
                                                </Button>
                                                {ds.status !== "deleted" && (
                                                    <>
                                                        <Button
                                                            size="sm"
                                                            variant="ghost"
                                                            onClick={() => onNavigate("#/schema")}
                                                            title="View in Schema Manager"
                                                        >
                                                            <IconSchema size={13} />
                                                        </Button>
                                                        <Button
                                                            size="sm"
                                                            variant="danger-outline"
                                                            disabled={actionBusyId === ds.dataset_id}
                                                            onClick={() => setConfirmDelete(ds)}
                                                            aria-label={`Delete ${ds.original_filename || ds.table_name}`}
                                                        >
                                                            <IconTrash size={13} />
                                                        </Button>
                                                    </>
                                                )}
                                                {ds.status === "deleted" && (
                                                    <Button
                                                        size="sm"
                                                        variant="secondary"
                                                        disabled={actionBusyId === ds.dataset_id}
                                                        onClick={() => handleRestore(ds)}
                                                    >
                                                        <IconRestore size={13} /> Restore
                                                    </Button>
                                                )}
                                            </div>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                )}
            </section>

            <DatasetUploadModal
                open={uploadOpen}
                onClose={() => setUploadOpen(false)}
                workspaceId={activeWorkspaceId}
                workspaceName={activeWorkspace?.name}
                onUploaded={() => refreshWorkspaceData(activeWorkspaceId)}
            />

            <Modal
                open={Boolean(confirmDelete)}
                onClose={() => !actionBusyId && setConfirmDelete(null)}
                title="Soft-Delete Dataset"
                footer={
                    <>
                        <Button
                            variant="secondary"
                            onClick={() => setConfirmDelete(null)}
                            disabled={Boolean(actionBusyId)}
                        >
                            Cancel
                        </Button>
                        <Button
                            variant="danger"
                            onClick={handleDelete}
                            disabled={Boolean(actionBusyId)}
                        >
                            {actionBusyId ? "Deleting…" : "Confirm Soft-Delete"}
                        </Button>
                    </>
                }
            >
                <p className="text-sm">
                    Soft-delete <strong>{confirmDelete?.original_filename || confirmDelete?.table_name}</strong> (table{" "}
                    <code>{confirmDelete?.table_name}</code>) from workspace{" "}
                    <strong>{activeWorkspace?.name || activeWorkspaceId}</strong>?
                </p>
                <p className="text-xs text-muted" style={{ marginTop: 10 }}>
                    This calls <code>DELETE /datasets/{"{dataset_id}"}</code>. The dataset will be removed from active schema queries but can be restored later from the Soft-Deleted tab.
                </p>
            </Modal>
        </div>
    );
}
