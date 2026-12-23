import { useEffect, useMemo, useState } from "react";
import { IconAssistant, IconHistory, IconInfo, IconRefresh, IconSearch } from "../components/Icons";
import Badge from "../components/ui/Badge";
import Button from "../components/ui/Button";
import EmptyState from "../components/ui/EmptyState";
import ErrorBanner from "../components/ui/ErrorBanner";
import LoadingState from "../components/ui/LoadingState";
import PageHeader from "../components/ui/PageHeader";
import { useApp } from "../context/AppContext";
import { getConversation, normalizeApiError } from "../services/api";
import { formatDateTime, getLanguageLabel, truncateText } from "../utils/formatters";

export default function QueryHistoryPage({ onNavigate }) {
    const {
        activeWorkspace,
        activeWorkspaceId,
        conversations,
        workspaceLoading,
        refreshWorkspaceData,
    } = useApp();

    const [entries, setEntries] = useState([]);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState(null);
    const [search, setSearch] = useState("");
    const [statusFilter, setStatusFilter] = useState("all");

    useEffect(() => {
        let cancelled = false;
        if (!activeWorkspaceId || conversations.length === 0) {
            Promise.resolve().then(() => {
                if (!cancelled) setEntries([]);
            });
            return () => {
                cancelled = true;
            };
        }
        const fetchTurns = async () => {
            setLoading(true);
            setError(null);
            try {
                const slice = conversations.slice(0, 25);
                const results = await Promise.allSettled(
                    slice.map((c) => getConversation(activeWorkspaceId, c.conversation_id, { limit: 100, offset: 0 }))
                );
                if (cancelled) return;
                const items = [];
                results.forEach((r, idx) => {
                    if (r.status !== "fulfilled") return;
                    const conv = r.value?.conversation || slice[idx];
                    const msgs = conv?.messages || [];
                    for (let i = 0; i < msgs.length; i++) {
                        const m = msgs[i];
                        if (m.role !== "user") continue;
                        const next = msgs[i + 1]?.role === "assistant" ? msgs[i + 1] : null;
                        items.push({
                            id: m.message_id,
                            conversationId: conv.conversation_id,
                            conversationTitle: conv.title || conv.conversation_id,
                            queryText: m.original_message,
                            language: m.source_language || next?.source_language || "en",
                            generatedSql: next?.generated_sql || null,
                            status: next?.processing_status || m.processing_status || "recorded",
                            rowCount: next?.result_metadata?.row_count ?? null,
                            timestamp: m.timestamp || conv.updated_at,
                        });
                    }
                });
                items.sort((a, b) => new Date(b.timestamp || 0) - new Date(a.timestamp || 0));
                setEntries(items);
            } catch (err) {
                if (!cancelled) setError(normalizeApiError(err, "Unable to load persisted query history."));
            } finally {
                if (!cancelled) setLoading(false);
            }
        };
        fetchTurns();
        return () => {
            cancelled = true;
        };
    }, [activeWorkspaceId, conversations]);

    const filtered = useMemo(() => {
        const q = search.trim().toLowerCase();
        return entries.filter((item) => {
            if (statusFilter !== "all" && item.status !== statusFilter) return false;
            if (!q) return true;
            return (
                (item.queryText || "").toLowerCase().includes(q) ||
                (item.generatedSql || "").toLowerCase().includes(q) ||
                (item.conversationTitle || "").toLowerCase().includes(q)
            );
        });
    }, [entries, search, statusFilter]);

    return (
        <div className="stack-6">
            <PageHeader
                breadcrumbs={[{ label: "Home", href: "#/" }, { label: "Query History" }]}
                title="Query History"
                description={`Persisted conversation turns in workspace "${activeWorkspace?.name || activeWorkspaceId || "—"}".`}
                actions={
                    <Button
                        variant="secondary"
                        onClick={() => refreshWorkspaceData(activeWorkspaceId)}
                        disabled={workspaceLoading || loading}
                    >
                        <IconRefresh size={15} /> Refresh
                    </Button>
                }
            />

            <div className="alert alert-info" role="note">
                <IconInfo size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                <span className="text-xs">
                    Aggregated directly from backend persistent conversations (<code>GET /workspaces/{"{id}"}/conversations</code>). The backend does not expose a separate flat global query-log endpoint or store full row payloads in history; open any thread in SQL Assistant to continue it.
                </span>
            </div>

            {error && <ErrorBanner error={error} />}

            <section className="card">
                <div className="flex-between flex-wrap" style={{ marginBottom: 16 }}>
                    <div style={{ position: "relative", width: "min(360px, 100%)" }}>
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
                            placeholder="Search questions, SQL, or conversation…"
                            aria-label="Search query history"
                            value={search}
                            onChange={(e) => setSearch(e.target.value)}
                        />
                    </div>
                    <select
                        className="topbar-select"
                        aria-label="Filter by execution status"
                        value={statusFilter}
                        onChange={(e) => setStatusFilter(e.target.value)}
                    >
                        <option value="all">All statuses</option>
                        <option value="completed">Completed</option>
                        <option value="clarification_required">Clarification Required</option>
                    </select>
                </div>

                {loading || workspaceLoading ? (
                    <LoadingState label="Loading persisted query turns…" rows={5} />
                ) : filtered.length === 0 ? (
                    <EmptyState
                        icon={<IconHistory size={22} />}
                        title={entries.length === 0 ? "No query history yet" : "No matching history entries"}
                        description="Questions submitted inside the SQL Assistant are persisted to your workspace automatically."
                        action={
                            <Button variant="primary" onClick={() => onNavigate("#/assistant")}>
                                <IconAssistant size={15} /> Open SQL Assistant
                            </Button>
                        }
                    />
                ) : (
                    <div className="table-wrap">
                        <table className="data-table">
                            <thead>
                                <tr>
                                    <th scope="col">Question & Conversation</th>
                                    <th scope="col">Language</th>
                                    <th scope="col">Generated SQL</th>
                                    <th scope="col">Status</th>
                                    <th scope="col" className="num">Rows</th>
                                    <th scope="col">Timestamp</th>
                                    <th scope="col">Action</th>
                                </tr>
                            </thead>
                            <tbody>
                                {filtered.map((item) => (
                                    <tr key={item.id}>
                                        <td style={{ maxWidth: 280 }}>
                                            <div className="font-medium text-sm">{item.queryText}</div>
                                            <div className="text-xs text-subtle truncate">
                                                {item.conversationTitle}
                                            </div>
                                        </td>
                                        <td>
                                            <Badge tone="primary">{getLanguageLabel(item.language)}</Badge>
                                        </td>
                                        <td style={{ maxWidth: 280 }}>
                                            {item.generatedSql ? (
                                                <code className="text-xs" style={{ wordBreak: "break-word" }}>
                                                    {truncateText(item.generatedSql, 96)}
                                                </code>
                                            ) : (
                                                <span className="cell-null">None</span>
                                            )}
                                        </td>
                                        <td>
                                            <Badge
                                                tone={
                                                    item.status === "completed"
                                                        ? "success"
                                                        : item.status === "clarification_required"
                                                            ? "warning"
                                                            : "neutral"
                                                }
                                            >
                                                {item.status}
                                            </Badge>
                                        </td>
                                        <td className="num">
                                            {item.rowCount !== null ? item.rowCount.toLocaleString() : "—"}
                                        </td>
                                        <td className="text-xs text-muted" style={{ whiteSpace: "nowrap" }}>
                                            {formatDateTime(item.timestamp)}
                                        </td>
                                        <td>
                                            <Button
                                                size="sm"
                                                variant="secondary"
                                                onClick={() =>
                                                    onNavigate(`#/assistant?conversation=${encodeURIComponent(item.conversationId)}`)
                                                }
                                            >
                                                Open
                                            </Button>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                )}
            </section>
        </div>
    );
}
