import { useCallback, useEffect, useState } from "react";
import { IconAssistant, IconChevronLeft, IconInfo, IconKey, IconRefresh } from "../components/Icons";
import Badge from "../components/ui/Badge";
import Button from "../components/ui/Button";
import EmptyState from "../components/ui/EmptyState";
import ErrorBanner from "../components/ui/ErrorBanner";
import LoadingState from "../components/ui/LoadingState";
import PageHeader from "../components/ui/PageHeader";
import { useApp } from "../context/AppContext";
import {
    getDatasetMetadata,
    getDatasetProfile,
    getDatasetSchema,
    normalizeApiError,
} from "../services/api";
import { formatDateTime, formatPercent } from "../utils/formatters";

export default function DatasetDetailPage({ datasetId, onNavigate }) {
    const { activeWorkspaceId, activeWorkspace } = useApp();
    const [tab, setTab] = useState("profile");
    const [meta, setMeta] = useState(null);
    const [profileData, setProfileData] = useState(null);
    const [schemaData, setSchemaData] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);

    const loadAll = useCallback(async () => {
        if (!datasetId) return;
        setLoading(true);
        setError(null);
        try {
            const [mRes, pRes] = await Promise.all([
                getDatasetMetadata(datasetId, { workspaceId: activeWorkspaceId }),
                getDatasetProfile(datasetId, { workspaceId: activeWorkspaceId }),
            ]);
            setMeta(mRes?.dataset || null);
            setProfileData(pRes || null);

            if (mRes?.dataset?.status === "active") {
                try {
                    const sRes = await getDatasetSchema(datasetId, { workspaceId: activeWorkspaceId });
                    setSchemaData(sRes || null);
                } catch {
                    setSchemaData(null);
                }
            } else {
                setSchemaData(null);
            }
        } catch (err) {
            setError(normalizeApiError(err, "Unable to load dataset details."));
        } finally {
            setLoading(false);
        }
    }, [datasetId, activeWorkspaceId]);

    useEffect(() => {
        let cancelled = false;
        if (!datasetId) return undefined;
        Promise.resolve().then(async () => {
            if (cancelled) return;
            await loadAll();
        });
        return () => {
            cancelled = true;
        };
    }, [datasetId, loadAll]);

    const tableName = meta?.table_name || profileData?.table_name;
    const liveTable = schemaData?.schema?.[tableName] || null;
    const columns = liveTable?.columns || [];
    const storedProfile = profileData?.stored_profile || {};
    const liveProfile = profileData?.live_table_profile || null;
    const colMapping = profileData?.column_mapping || meta?.column_mapping || [];

    const missingValuesMap = storedProfile?.missing_values || {};
    const dataTypesMap = storedProfile?.data_types || {};
    const uniqueMap = storedProfile?.unique_value_estimates || {};
    const colKeys =
        columns.length > 0
            ? columns.map((c) => c.name)
            : Object.keys(dataTypesMap);

    return (
        <div className="stack-6">
            <PageHeader
                breadcrumbs={[
                    { label: "Home", href: "#/" },
                    { label: "Datasets", href: "#/datasets" },
                    { label: meta?.original_filename || datasetId },
                ]}
                title={meta?.original_filename || "Dataset Details"}
                description={`Workspace: ${activeWorkspace?.name || activeWorkspaceId || "—"}`}
                actions={
                    <>
                        <Button variant="secondary" onClick={() => onNavigate("#/datasets")}>
                            <IconChevronLeft size={15} /> Back to Datasets
                        </Button>
                        <Button variant="secondary" onClick={loadAll} disabled={loading}>
                            <IconRefresh size={15} /> Refresh
                        </Button>
                        {meta?.status === "active" && (
                            <Button
                                variant="primary"
                                onClick={() =>
                                    onNavigate(`#/assistant?dataset=${encodeURIComponent(datasetId)}`)
                                }
                            >
                                <IconAssistant size={15} /> Query Dataset
                            </Button>
                        )}
                    </>
                }
            />

            {error && <ErrorBanner error={error} />}

            {loading ? (
                <div className="card">
                    <LoadingState label="Loading dataset metadata and profile…" rows={6} />
                </div>
            ) : !meta ? (
                <div className="card">
                    <EmptyState
                        icon={<IconInfo size={22} />}
                        title="Dataset not found"
                        description="The dataset may belong to a different workspace or no longer exist."
                        action={
                            <Button variant="secondary" onClick={() => onNavigate("#/datasets")}>
                                Return to Datasets
                            </Button>
                        }
                    />
                </div>
            ) : (
                <>
                    {/* Metadata Summary */}
                    <div className="grid-stats">
                        <div className="metric-card">
                            <span className="metric-label">SQLite Table</span>
                            <div className="metric-value font-mono" style={{ fontSize: "1.1rem" }}>
                                {meta.table_name}
                            </div>
                            <span className="metric-meta">
                                Format: {String(meta.file_format || "—").toUpperCase()}
                                {meta.selected_sheet ? ` · Sheet: ${meta.selected_sheet}` : ""}
                            </span>
                        </div>
                        <div className="metric-card">
                            <span className="metric-label">Rows</span>
                            <div className="metric-value">
                                {typeof meta.row_count === "number" ? meta.row_count.toLocaleString() : "—"}
                            </div>
                            <span className="metric-meta">
                                Duplicate rows: {storedProfile.duplicate_rows ?? "—"}
                            </span>
                        </div>
                        <div className="metric-card">
                            <span className="metric-label">Columns</span>
                            <div className="metric-value">
                                {typeof meta.column_count === "number" ? meta.column_count.toLocaleString() : "—"}
                            </div>
                            <span className="metric-meta">
                                Empty rows: {storedProfile.completely_empty_rows ?? "—"}
                            </span>
                        </div>
                        <div className="metric-card">
                            <span className="metric-label">Status</span>
                            <div style={{ marginTop: 4 }}>
                                <Badge tone={meta.status === "deleted" ? "danger" : "success"}>
                                    {meta.status || "active"}
                                </Badge>
                            </div>
                            <span className="metric-meta">
                                Uploaded: {formatDateTime(meta.uploaded_at)}
                            </span>
                        </div>
                    </div>

                    <section className="card">
                        <div className="tabs" role="tablist">
                            <button
                                type="button"
                                role="tab"
                                aria-selected={tab === "profile"}
                                className={`tab-btn ${tab === "profile" ? "active" : ""}`}
                                onClick={() => setTab("profile")}
                            >
                                Columns & Profile
                            </button>
                            <button
                                type="button"
                                role="tab"
                                aria-selected={tab === "samples"}
                                className={`tab-btn ${tab === "samples" ? "active" : ""}`}
                                onClick={() => setTab("samples")}
                            >
                                Distinct Sample Values
                            </button>
                            <button
                                type="button"
                                role="tab"
                                aria-selected={tab === "mapping"}
                                className={`tab-btn ${tab === "mapping" ? "active" : ""}`}
                                onClick={() => setTab("mapping")}
                            >
                                Column Normalization Mapping
                            </button>
                        </div>

                        {tab === "profile" && (
                            <div className="stack-4">
                                {storedProfile.missing_value_policy && (
                                    <div className="alert alert-info">
                                        <IconInfo size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                                        <div className="alert-body text-xs">
                                            <strong>Missing-value policy (backend):</strong>{" "}
                                            {typeof storedProfile.missing_value_policy === "string"
                                                ? storedProfile.missing_value_policy
                                                : JSON.stringify(storedProfile.missing_value_policy)}
                                        </div>
                                    </div>
                                )}

                                {colKeys.length === 0 ? (
                                    <p className="text-sm text-muted">No column profile information available.</p>
                                ) : (
                                    <div className="table-wrap">
                                        <table className="data-table">
                                            <thead>
                                                <tr>
                                                    <th scope="col">Column</th>
                                                    <th scope="col">Data Type</th>
                                                    <th scope="col">Role / Keys</th>
                                                    <th scope="col" className="num">Nulls</th>
                                                    <th scope="col" className="num">Null %</th>
                                                    <th scope="col" className="num">Distinct</th>
                                                    <th scope="col" className="num">Uniqueness</th>
                                                </tr>
                                            </thead>
                                            <tbody>
                                                {colKeys.map((name) => {
                                                    const liveCol = columns.find((c) => c.name === name);
                                                    const nulls = liveCol?.missing_count ?? missingValuesMap[name];
                                                    const distinct = liveCol?.distinct_count ?? uniqueMap[name];
                                                    return (
                                                        <tr key={name}>
                                                            <td className="font-mono font-semibold">{name}</td>
                                                            <td>
                                                                <Badge tone="neutral">
                                                                    {liveCol?.type || dataTypesMap[name] || "—"}
                                                                </Badge>
                                                                {liveCol?.inferred_type && (
                                                                    <span className="text-xs text-subtle" style={{ marginLeft: 6 }}>
                                                                        {liveCol.inferred_type}
                                                                    </span>
                                                                )}
                                                            </td>
                                                            <td>
                                                                <div className="flex-row" style={{ gap: 4 }}>
                                                                    {liveCol?.primary_key && (
                                                                        <Badge tone="primary">
                                                                            <IconKey size={10} /> PK
                                                                        </Badge>
                                                                    )}
                                                                    {liveCol?.foreign_key && (
                                                                        <Badge tone="info">FK</Badge>
                                                                    )}
                                                                    {liveCol?.key_role && (
                                                                        <span className="text-xs text-subtle">
                                                                            {liveCol.key_role}
                                                                        </span>
                                                                    )}
                                                                </div>
                                                            </td>
                                                            <td className="num">
                                                                {nulls !== undefined ? nulls.toLocaleString() : "—"}
                                                            </td>
                                                            <td className="num">
                                                                {liveCol?.null_proportion !== undefined
                                                                    ? formatPercent(liveCol.null_proportion)
                                                                    : "—"}
                                                            </td>
                                                            <td className="num">
                                                                {distinct !== undefined ? distinct.toLocaleString() : "—"}
                                                            </td>
                                                            <td className="num">
                                                                {liveCol?.uniqueness_ratio !== undefined
                                                                    ? formatPercent(liveCol.uniqueness_ratio)
                                                                    : "—"}
                                                            </td>
                                                        </tr>
                                                    );
                                                })}
                                            </tbody>
                                        </table>
                                    </div>
                                )}

                                {liveProfile && (
                                    <p className="text-xs text-subtle">
                                        Live table profile extracted directly from SQLite via <code>GET /datasets/{"{id}"}/profile</code>.
                                    </p>
                                )}
                            </div>
                        )}

                        {tab === "samples" && (
                            <div className="stack-4">
                                <div className="alert alert-info">
                                    <IconInfo size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                                    <div className="alert-body text-xs">
                                        The backend API does not currently expose a paginated raw-row preview endpoint (e.g., <code>/datasets/{"{id}"}/preview</code>). Below are the backend-extracted distinct sample values (up to 20 per column) from <code>GET /datasets/{"{id}"}/schema</code>. To inspect rows directly, query this dataset in the <strong>SQL Assistant</strong>.
                                    </div>
                                </div>

                                {columns.length === 0 ? (
                                    <p className="text-sm text-muted">
                                        Sample values are unavailable{meta.status === "deleted" ? " because this dataset is soft-deleted." : "."}
                                    </p>
                                ) : (
                                    <div className="table-wrap">
                                        <table className="data-table">
                                            <thead>
                                                <tr>
                                                    <th scope="col">Column</th>
                                                    <th scope="col">Distinct Non-Null Sample Values (Backend)</th>
                                                </tr>
                                            </thead>
                                            <tbody>
                                                {columns.map((col) => (
                                                    <tr key={col.name}>
                                                        <td className="font-mono font-semibold" style={{ whiteSpace: "nowrap" }}>
                                                            {col.name}
                                                        </td>
                                                        <td>
                                                            {Array.isArray(col.sample_values) && col.sample_values.length > 0 ? (
                                                                <div className="flex-row flex-wrap" style={{ gap: 6 }}>
                                                                    {col.sample_values.map((val, idx) => (
                                                                        <Badge key={idx} tone="neutral">
                                                                            {String(val)}
                                                                        </Badge>
                                                                    ))}
                                                                </div>
                                                            ) : (
                                                                <span className="cell-null">No non-null samples</span>
                                                            )}
                                                        </td>
                                                    </tr>
                                                ))}
                                            </tbody>
                                        </table>
                                    </div>
                                )}
                            </div>
                        )}

                        {tab === "mapping" && (
                            colMapping.length === 0 ? (
                                <p className="text-sm text-muted">
                                    No column normalization mapping was recorded for this dataset.
                                </p>
                            ) : (
                                <div className="table-wrap">
                                    <table className="data-table">
                                        <thead>
                                            <tr>
                                                <th scope="col">Original Header</th>
                                                <th scope="col">Normalized SQL Column</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            {colMapping.map((m, idx) => (
                                                <tr key={idx}>
                                                    <td>{m.original_name || m.original || "—"}</td>
                                                    <td className="font-mono">{m.sql_name || m.normalized || "—"}</td>
                                                </tr>
                                            ))}
                                        </tbody>
                                    </table>
                                </div>
                            )
                        )}
                    </section>
                </>
            )}
        </div>
    );
}
