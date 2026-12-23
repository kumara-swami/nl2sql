import { useMemo, useState } from "react";
import SchemaDiagram from "../components/SchemaDiagram";
import {
    IconAlert,
    IconCheck,
    IconClose,
    IconKey,
    IconLink,
    IconRefresh,
    IconSchema,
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
import {
    confirmRelationship,
    normalizeApiError,
    rejectRelationship,
} from "../services/api";
import { RELATIONSHIP_STATUS_META } from "../utils/constants";
import { formatDateTime, formatPercent } from "../utils/formatters";

export default function SchemaManagerPage({ onNavigate }) {
    const {
        activeWorkspace,
        activeWorkspaceId,
        schemaData,
        relationshipsData,
        workspaceLoading,
        workspaceError,
        schemaMissing,
        refreshWorkspaceData,
        pushToast,
    } = useApp();

    const [activeTab, setActiveTab] = useState("diagram");
    const [relFilter, setRelFilter] = useState("all");
    const [selectedTable, setSelectedTable] = useState(null);
    const [pendingAction, setPendingAction] = useState(null); // { type: "confirm"|"reject"|"reconfirm", rel }
    const [busyId, setBusyId] = useState(null);
    const [actionError, setActionError] = useState(null);

    const schema = useMemo(() => schemaData?.schema || {}, [schemaData]);
    const tables = useMemo(() => schemaData?.tables || [], [schemaData]);
    const effectiveSelectedTable =
        selectedTable && tables.includes(selectedTable) ? selectedTable : (tables[0] || null);

    const allRelationships = useMemo(
        () => relationshipsData?.relationships || [],
        [relationshipsData]
    );
    const declared = relationshipsData?.declared || [];
    const confirmed = relationshipsData?.confirmed || [];
    const suggested = relationshipsData?.suggested || [];
    const stale = relationshipsData?.stale || [];
    const rejected = relationshipsData?.rejected || [];

    const filteredRelationships = useMemo(() => {
        if (relFilter === "all") return allRelationships;
        return allRelationships.filter((r) => String(r.status || "").toLowerCase() === relFilter);
    }, [allRelationships, relFilter]);

    const handleExecuteAction = async () => {
        if (!pendingAction) return;
        const { type, rel } = pendingAction;
        const relId = rel.relationship_id;
        setBusyId(relId);
        setActionError(null);
        try {
            if (type === "reject") {
                await rejectRelationship(activeWorkspaceId, relId);
                pushToast({
                    tone: "info",
                    title: "Relationship rejected",
                    message: `${rel.source_table}.${rel.source_column} ↔ ${rel.target_table}.${rel.target_column} excluded from JOIN planning.`,
                });
            } else {
                await confirmRelationship(activeWorkspaceId, relId, {
                    reconfirm: type === "reconfirm",
                });
                pushToast({
                    tone: "success",
                    title: type === "reconfirm" ? "Relationship reconfirmed" : "Relationship confirmed",
                    message: `${rel.source_table}.${rel.source_column} ↔ ${rel.target_table}.${rel.target_column} is now approved for JOINs.`,
                });
            }
            setPendingAction(null);
            await refreshWorkspaceData(activeWorkspaceId);
        } catch (err) {
            setActionError(normalizeApiError(err, "Relationship update failed."));
            setPendingAction(null);
        } finally {
            setBusyId(null);
        }
    };

    const renderRelCard = (rel) => {
        const status = String(rel.status || (rel.verified ? "confirmed" : "suggested")).toLowerCase();
        const meta = RELATIONSHIP_STATUS_META[status] || RELATIONSHIP_STATUS_META.suggested;
        const srcCol = rel.source_column || rel.left_column;
        const tgtCol = rel.target_column || rel.right_column;
        const srcTbl = rel.source_table || rel.left_table;
        const tgtTbl = rel.target_table || rel.right_table;
        const confidence =
            typeof rel.confidence_score === "number"
                ? formatPercent(rel.confidence_score)
                : (rel.confidence || "—");

        return (
            <div key={rel.relationship_id} className={`rel-card ${status}`}>
                <div className="flex-between flex-wrap">
                    <div className="flex-row flex-wrap" style={{ gap: 8 }}>
                        <Badge tone={meta.tone}>{meta.label}</Badge>
                        <code className="font-semibold" style={{ fontSize: "0.875rem" }}>
                            {srcTbl}.{srcCol} ↔ {tgtTbl}.{tgtCol}
                        </code>
                        {rel.cardinality && <Badge tone="neutral">{rel.cardinality}</Badge>}
                    </div>
                    <span className="text-xs text-muted">
                        Confidence: <strong>{confidence}</strong>
                    </span>
                </div>

                <p className="text-xs text-muted">{meta.description}</p>

                {status === "stale" && (
                    <div className="alert alert-danger" style={{ padding: "8px 12px" }}>
                        <IconAlert size={15} style={{ flexShrink: 0, marginTop: 1 }} />
                        <span className="text-xs">
                            Schema changed since this relationship was recorded. Reconfirming explicitly re-validates it against the current schema fingerprint.
                        </span>
                    </div>
                )}

                {Array.isArray(rel.evidence) && rel.evidence.length > 0 && (
                    <div style={{ background: "var(--color-bg-subtle)", padding: "8px 12px", borderRadius: 6 }}>
                        <div className="text-xs font-semibold text-subtle" style={{ marginBottom: 4 }}>
                            Discovery Evidence
                        </div>
                        <ul className="text-xs text-muted" style={{ margin: 0, paddingLeft: "1.1rem" }}>
                            {rel.evidence.slice(0, 6).map((item, i) => (
                                <li key={i}>{item}</li>
                            ))}
                        </ul>
                    </div>
                )}

                <div className="flex-between flex-wrap">
                    <span className="text-xs text-subtle">
                        ID: <code>{rel.relationship_id}</code>
                        {rel.confirmed_at ? ` · Confirmed ${formatDateTime(rel.confirmed_at)}` : ""}
                        {rel.rejected_at ? ` · Rejected ${formatDateTime(rel.rejected_at)}` : ""}
                    </span>

                    <div className="flex-row" style={{ gap: 6 }}>
                        {status === "suggested" && (
                            <>
                                <Button
                                    size="sm"
                                    variant="success"
                                    disabled={busyId === rel.relationship_id}
                                    onClick={() => setPendingAction({ type: "confirm", rel })}
                                >
                                    <IconCheck size={13} /> Confirm
                                </Button>
                                <Button
                                    size="sm"
                                    variant="danger-outline"
                                    disabled={busyId === rel.relationship_id}
                                    onClick={() => setPendingAction({ type: "reject", rel })}
                                >
                                    <IconClose size={13} /> Reject
                                </Button>
                            </>
                        )}
                        {status === "stale" && (
                            <>
                                <Button
                                    size="sm"
                                    variant="primary"
                                    disabled={busyId === rel.relationship_id}
                                    onClick={() => setPendingAction({ type: "reconfirm", rel })}
                                >
                                    <IconCheck size={13} /> Reconfirm
                                </Button>
                                <Button
                                    size="sm"
                                    variant="danger-outline"
                                    disabled={busyId === rel.relationship_id}
                                    onClick={() => setPendingAction({ type: "reject", rel })}
                                >
                                    <IconClose size={13} /> Reject
                                </Button>
                            </>
                        )}
                        {status === "confirmed" && (
                            <Button
                                size="sm"
                                variant="danger-outline"
                                disabled={busyId === rel.relationship_id}
                                onClick={() => setPendingAction({ type: "reject", rel })}
                            >
                                <IconClose size={13} /> Reject
                            </Button>
                        )}
                    </div>
                </div>
            </div>
        );
    };

    return (
        <div className="stack-6">
            <PageHeader
                breadcrumbs={[{ label: "Home", href: "#/" }, { label: "Schema Manager" }]}
                title="Schema Manager"
                description={`Inspect dynamic tables, keys, and workspace-scoped relationships for "${activeWorkspace?.name || activeWorkspaceId || "—"}".`}
                actions={
                    <Button
                        variant="secondary"
                        onClick={() => refreshWorkspaceData(activeWorkspaceId)}
                        disabled={workspaceLoading}
                    >
                        <IconRefresh size={15} />
                        Refresh Schema
                    </Button>
                }
            />

            {(workspaceError || actionError) && (
                <ErrorBanner
                    error={actionError || workspaceError}
                    onDismiss={() => setActionError(null)}
                />
            )}

            {stale.length > 0 && (
                <ErrorBanner
                    tone="warning"
                    title={`${stale.length} Stale Relationship${stale.length === 1 ? "" : "s"} Detected`}
                    message="The underlying schema changed after these relationships were recorded. Review and reconfirm or reject them before running multi-table JOIN queries."
                    action={
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => {
                                setActiveTab("relationships");
                                setRelFilter("stale");
                            }}
                        >
                            Review Stale
                        </Button>
                    }
                />
            )}

            {workspaceLoading && !tables.length ? (
                <div className="card">
                    <LoadingState label="Extracting schema and relationships…" rows={5} />
                </div>
            ) : schemaMissing || tables.length === 0 ? (
                <div className="card">
                    <EmptyState
                        icon={<IconSchema size={22} />}
                        title="No schema available"
                        description="Upload at least one CSV or Excel dataset to this workspace to inspect tables, columns, and inferred relationships."
                        action={
                            <Button variant="primary" onClick={() => onNavigate("#/datasets")}>
                                <IconUpload size={15} /> Go to Datasets
                            </Button>
                        }
                    />
                </div>
            ) : (
                <>
                    {/* Summary Chips */}
                    <div className="flex-row flex-wrap" style={{ gap: 8 }}>
                        <Badge tone="neutral">{tables.length} table(s)</Badge>
                        <Badge tone="success">{declared.length} declared FK</Badge>
                        <Badge tone="info">{confirmed.length} confirmed</Badge>
                        <Badge tone="warning">{suggested.length} suggested</Badge>
                        <Badge tone="danger">{stale.length} stale</Badge>
                        <Badge tone="neutral">{rejected.length} rejected</Badge>
                        {schema._schema_fingerprint && (
                            <span className="text-xs text-subtle font-mono">
                                Fingerprint: {schema._schema_fingerprint}
                            </span>
                        )}
                    </div>

                    <section className="card">
                        <div className="tabs" role="tablist" aria-label="Schema Manager views">
                            <button
                                type="button"
                                role="tab"
                                aria-selected={activeTab === "diagram"}
                                className={`tab-btn ${activeTab === "diagram" ? "active" : ""}`}
                                onClick={() => setActiveTab("diagram")}
                            >
                                Visual Diagram
                            </button>
                            <button
                                type="button"
                                role="tab"
                                aria-selected={activeTab === "tables"}
                                className={`tab-btn ${activeTab === "tables" ? "active" : ""}`}
                                onClick={() => setActiveTab("tables")}
                            >
                                Tables & Columns ({tables.length})
                            </button>
                            <button
                                type="button"
                                role="tab"
                                aria-selected={activeTab === "relationships"}
                                className={`tab-btn ${activeTab === "relationships" ? "active" : ""}`}
                                onClick={() => setActiveTab("relationships")}
                            >
                                Relationships ({allRelationships.length})
                            </button>
                        </div>

                        {activeTab === "diagram" && (
                            <div className="stack-4">
                                <SchemaDiagram
                                    schema={schema}
                                    relationships={allRelationships}
                                    selectedTable={effectiveSelectedTable}
                                    onSelectTable={(tbl) => setSelectedTable(tbl)}
                                />
                                {effectiveSelectedTable && schema[effectiveSelectedTable] && (
                                    <div style={{ background: "var(--color-bg-subtle)", padding: 14, borderRadius: 8, border: "1px solid var(--color-border)" }}>
                                        <div className="flex-between flex-wrap" style={{ marginBottom: 8 }}>
                                            <span className="font-semibold font-mono text-sm">
                                                Selected: {effectiveSelectedTable}
                                            </span>
                                            <Button
                                                size="sm"
                                                variant="secondary"
                                                onClick={() => setActiveTab("tables")}
                                            >
                                                Inspect Columns
                                            </Button>
                                        </div>
                                        <div className="flex-row flex-wrap" style={{ gap: 6 }}>
                                            {(schema[effectiveSelectedTable].columns || []).map((c) => (
                                                <Badge key={c.name} tone={c.primary_key ? "primary" : c.foreign_key ? "info" : "neutral"}>
                                                    {c.primary_key ? "PK " : c.foreign_key ? "FK " : ""}
                                                    {c.name} ({c.inferred_type || c.type})
                                                </Badge>
                                            ))}
                                        </div>
                                    </div>
                                )}
                            </div>
                        )}

                        {activeTab === "tables" && (
                            <div className="stack-4">
                                <div className="flex-row flex-wrap" style={{ gap: 8 }}>
                                    {tables.map((t) => (
                                        <Button
                                            key={t}
                                            size="sm"
                                            variant={effectiveSelectedTable === t ? "primary" : "secondary"}
                                            onClick={() => setSelectedTable(t)}
                                        >
                                            {t}
                                        </Button>
                                    ))}
                                </div>

                                {effectiveSelectedTable && schema[effectiveSelectedTable] && (() => {
                                    const tbl = schema[effectiveSelectedTable];
                                    const fks = tbl.foreign_keys || [];
                                    return (
                                        <div className="stack-4">
                                            <div className="flex-between flex-wrap">
                                                <div>
                                                    <h3 className="font-mono" style={{ fontSize: "1.05rem" }}>
                                                        {effectiveSelectedTable}
                                                    </h3>
                                                    <p className="text-xs text-muted">
                                                        {tbl.row_count?.toLocaleString?.() ?? "—"} rows ·{" "}
                                                        {tbl.column_count ?? tbl.columns?.length ?? 0} columns
                                                        {tbl.original_filename ? ` · Source: ${tbl.original_filename}` : ""}
                                                    </p>
                                                </div>
                                                <div className="flex-row flex-wrap">
                                                    {(tbl.primary_keys || []).length > 0 && (
                                                        <Badge tone="primary">
                                                            <IconKey size={11} /> PK: {tbl.primary_keys.join(", ")}
                                                        </Badge>
                                                    )}
                                                    {fks.length > 0 && (
                                                        <Badge tone="info">
                                                            <IconLink size={11} /> {fks.length} FK constraint(s)
                                                        </Badge>
                                                    )}
                                                </div>
                                            </div>

                                            <div className="table-wrap">
                                                <table className="data-table">
                                                    <thead>
                                                        <tr>
                                                            <th scope="col">Column</th>
                                                            <th scope="col">SQLite Type</th>
                                                            <th scope="col">Key / Role</th>
                                                            <th scope="col">Nullable</th>
                                                            <th scope="col" className="num">Nulls</th>
                                                            <th scope="col" className="num">Distinct</th>
                                                        </tr>
                                                    </thead>
                                                    <tbody>
                                                        {(tbl.columns || []).map((col) => (
                                                            <tr key={col.name}>
                                                                <td className="font-mono font-semibold">{col.name}</td>
                                                                <td>
                                                                    <span className="font-mono text-xs">{col.type || "TEXT"}</span>
                                                                    {col.inferred_type && (
                                                                        <span style={{ marginLeft: 6 }}>
                                                                            <Badge tone="neutral" title="Inferred semantic affinity">
                                                                                {col.inferred_type}
                                                                            </Badge>
                                                                        </span>
                                                                    )}
                                                                </td>
                                                                <td>
                                                                    <div className="flex-row" style={{ gap: 4 }}>
                                                                        {col.primary_key && <Badge tone="primary">PK</Badge>}
                                                                        {col.foreign_key && <Badge tone="info">FK</Badge>}
                                                                        {!col.primary_key && !col.foreign_key && (
                                                                            <span className="text-xs text-subtle">
                                                                                {col.key_role || "—"}
                                                                            </span>
                                                                        )}
                                                                    </div>
                                                                </td>
                                                                <td className="text-xs">{col.nullable ? "Yes" : "No"}</td>
                                                                <td className="num">{col.missing_count ?? "—"}</td>
                                                                <td className="num">{col.distinct_count ?? "—"}</td>
                                                            </tr>
                                                        ))}
                                                    </tbody>
                                                </table>
                                            </div>

                                            {fks.length > 0 && (
                                                <div className="stack-2">
                                                    <div className="text-xs font-semibold text-subtle" style={{ textTransform: "uppercase" }}>
                                                        Declared Foreign Keys
                                                    </div>
                                                    {fks.map((fk, idx) => (
                                                        <div key={idx} className="text-sm font-mono">
                                                            ({(fk.column || []).join(", ")}) → {fk.references_table}(
                                                            {(fk.references_column || []).join(", ")})
                                                        </div>
                                                    ))}
                                                </div>
                                            )}
                                        </div>
                                    );
                                })()}
                            </div>
                        )}

                        {activeTab === "relationships" && (
                            <div className="stack-4">
                                <div className="flex-row flex-wrap" style={{ gap: 6 }}>
                                    {[
                                        { id: "all", label: `All (${allRelationships.length})` },
                                        { id: "declared", label: `Declared (${declared.length})` },
                                        { id: "confirmed", label: `Confirmed (${confirmed.length})` },
                                        { id: "suggested", label: `Suggested (${suggested.length})` },
                                        { id: "stale", label: `Stale (${stale.length})` },
                                        { id: "rejected", label: `Rejected (${rejected.length})` },
                                    ].map((f) => (
                                        <Button
                                            key={f.id}
                                            size="sm"
                                            variant={relFilter === f.id ? "primary" : "secondary"}
                                            onClick={() => setRelFilter(f.id)}
                                        >
                                            {f.label}
                                        </Button>
                                    ))}
                                </div>

                                <div className="alert alert-info">
                                    <IconLink size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                                    <span className="text-xs">
                                        Inferred (<strong>Suggested</strong>) relationships are never automatically approved or used in SQL JOINs. Only <strong>Declared FKs</strong> and explicitly <strong>Confirmed</strong> relationships are trusted by the query planner.
                                    </span>
                                </div>

                                {filteredRelationships.length === 0 ? (
                                    <EmptyState
                                        icon={<IconLink size={22} />}
                                        title="No relationships in this view"
                                        description={
                                            tables.length < 2
                                                ? "Upload a second related dataset to discover cross-table join candidates."
                                                : "No relationships match the selected lifecycle filter."
                                        }
                                    />
                                ) : (
                                    <div className="stack-3">
                                        {filteredRelationships.map(renderRelCard)}
                                    </div>
                                )}
                            </div>
                        )}
                    </section>
                </>
            )}

            {/* Explicit confirmation / rejection warning modal */}
            <Modal
                open={Boolean(pendingAction)}
                onClose={() => !busyId && setPendingAction(null)}
                title={
                    pendingAction?.type === "reject"
                        ? "Reject Relationship"
                        : pendingAction?.type === "reconfirm"
                            ? "Reconfirm Stale Relationship"
                            : "Confirm Relationship for JOINs"
                }
                footer={
                    <>
                        <Button variant="secondary" onClick={() => setPendingAction(null)} disabled={Boolean(busyId)}>
                            Cancel
                        </Button>
                        <Button
                            variant={pendingAction?.type === "reject" ? "danger" : "success"}
                            onClick={handleExecuteAction}
                            disabled={Boolean(busyId)}
                        >
                            {busyId
                                ? "Updating…"
                                : pendingAction?.type === "reject"
                                    ? "Yes, Reject Relationship"
                                    : pendingAction?.type === "reconfirm"
                                        ? "Yes, Reconfirm"
                                        : "Yes, Confirm Relationship"}
                        </Button>
                    </>
                }
            >
                {pendingAction && (
                    <div className="stack-3">
                        <div className="alert alert-warning">
                            <IconAlert size={18} style={{ flexShrink: 0, marginTop: 2 }} />
                            <div className="alert-body text-sm">
                                {pendingAction.type === "reject"
                                    ? "Rejecting prevents the SQL planner from using this join path unless manually changed later."
                                    : "Confirming authorizes the NL-to-SQL planner to generate JOIN queries across these columns in this workspace. Verify that both columns represent the same entity key."}
                            </div>
                        </div>
                        <div className="card card-compact font-mono text-sm">
                            {pendingAction.rel.source_table || pendingAction.rel.left_table}.
                            {pendingAction.rel.source_column || pendingAction.rel.left_column}
                            {" ↔ "}
                            {pendingAction.rel.target_table || pendingAction.rel.right_table}.
                            {pendingAction.rel.target_column || pendingAction.rel.right_column}
                        </div>
                    </div>
                )}
            </Modal>
        </div>
    );
}
