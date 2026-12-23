import { useCallback, useEffect, useRef, useState } from "react";
import ExplanationCard from "../components/ExplanationCard";
import {
    IconAlert,
    IconAssistant,
    IconClose,
    IconGlobe,
    IconHistory,
    IconPlus,
    IconRefresh,
    IconSend,
    IconSpinner,
    IconTrash,
    IconUpload,
} from "../components/Icons";
import ResultTable from "../components/ResultTable";
import SQLDisplay from "../components/SQLDisplay";
import Badge from "../components/ui/Badge";
import Button from "../components/ui/Button";
import EmptyState from "../components/ui/EmptyState";
import ErrorBanner from "../components/ui/ErrorBanner";
import LoadingState from "../components/ui/LoadingState";
import Modal from "../components/ui/Modal";
import Visualization from "../components/Visualization";
import { useApp } from "../context/AppContext";
import {
    createConversation,
    deleteConversation,
    getConversation,
    getConversationState,
    normalizeApiError,
    resetConversationContext,
    sendConversationMessage,
} from "../services/api";
import { RESPONSE_LANGUAGE_OPTIONS } from "../utils/constants";
import { formatDateTime, getLanguageLabel, truncateText } from "../utils/formatters";

const SAMPLE_PROMPTS = [
    { lang: "EN", text: "Show the first 10 records." },
    { lang: "EN", text: "Count the total number of rows." },
    { lang: "TE", text: "మొత్తం రికార్డుల సంఖ్య ఎంత?" },
    { lang: "Mix", text: "మొదటి 10 records చూపించు." },
    { lang: "Translit", text: "mottam records enni unnayi?" },
];

export default function SQLAssistantPage({ queryParams = {}, onNavigate }) {
    const {
        activeWorkspace,
        activeWorkspaceId,
        datasets,
        schemaData,
        schemaMissing,
        conversations,
        preferredLanguage,
        setPreferredLanguage,
        healthStatus,
        refreshWorkspaceData,
        pushToast,
    } = useApp();

    const [activeConversationId, setActiveConversationId] = useState(null);
    const [conversationDetail, setConversationDetail] = useState(null);
    const [conversationState, setConversationState] = useState(null);
    const [messages, setMessages] = useState([]);
    const [revision, setRevision] = useState(0);
    const [loadingConv, setLoadingConv] = useState(false);

    // Rich runtime payloads keyed by message_id or turn index (session enhancement over persisted DB fields)
    const [livePayloads, setLivePayloads] = useState({});
    const [lastResponse, setLastResponse] = useState(null);

    const [selectedDatasetId, setSelectedDatasetId] = useState(queryParams.dataset || "");
    const [draft, setDraft] = useState("");
    const [submitting, setSubmitting] = useState(false);
    const [error, setError] = useState(null);
    const [drawerOpen, setDrawerOpen] = useState(false);
    const [deleteTarget, setDeleteTarget] = useState(null);

    const streamEndRef = useRef(null);
    const loadTokenRef = useRef(0);
    const submittingRef = useRef(false);

    const loadConversation = useCallback(
        async (cid) => {
            if (!activeWorkspaceId || !cid) {
                setActiveConversationId(null);
                setConversationDetail(null);
                setConversationState(null);
                setMessages([]);
                setRevision(0);
                setLastResponse(null);
                return;
            }

            const token = ++loadTokenRef.current;
            setLoadingConv(true);
            setError(null);
            try {
                const [detailRes, stateRes] = await Promise.all([
                    getConversation(activeWorkspaceId, cid, { limit: 200, offset: 0 }),
                    getConversationState(activeWorkspaceId, cid).catch(() => null),
                ]);
                if (token !== loadTokenRef.current) return;
                const conv = detailRes?.conversation;
                setActiveConversationId(cid);
                setConversationDetail(conv || null);
                setMessages(conv?.messages || []);
                setRevision(conv?.current_revision ?? 0);
                setConversationState(stateRes || null);
                setLastResponse(null);
                setDrawerOpen(false);
            } catch (err) {
                if (token !== loadTokenRef.current) return;
                setError(normalizeApiError(err, "Failed to load conversation."));
            } finally {
                if (token === loadTokenRef.current) setLoadingConv(false);
            }
        },
        [activeWorkspaceId]
    );

    // Auto-select conversation from URL query param or most recent in workspace.
    useEffect(() => {
        if (!activeWorkspaceId) return undefined;
        let cancelled = false;
        const urlCid = queryParams.conversation;
        if (urlCid && urlCid !== activeConversationId) {
            Promise.resolve().then(() => {
                if (!cancelled) loadConversation(urlCid);
            });
            return () => {
                cancelled = true;
            };
        }
        if (!activeConversationId && conversations.length > 0 && !urlCid) {
            Promise.resolve().then(() => {
                if (!cancelled) loadConversation(conversations[0].conversation_id);
            });
        }
        return () => {
            cancelled = true;
        };
    }, [activeWorkspaceId, queryParams.conversation, conversations, activeConversationId, loadConversation]);

    useEffect(() => {
        streamEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }, [messages.length, lastResponse, submitting]);

    const handleNewConversation = async () => {
        if (!activeWorkspaceId || submitting) return;
        setError(null);
        try {
            const res = await createConversation(activeWorkspaceId, {
                preferredLanguage: preferredLanguage || null,
            });
            const cid = res?.conversation?.conversation_id;
            await refreshWorkspaceData(activeWorkspaceId);
            if (cid) {
                setActiveConversationId(cid);
                setConversationDetail(res.conversation);
                setMessages([]);
                setRevision(res.conversation.current_revision ?? 0);
                setConversationState(null);
                setLastResponse(null);
                setLivePayloads({});
                setDrawerOpen(false);
            }
        } catch (err) {
            setError(normalizeApiError(err, "Failed to create conversation."));
        }
    };

    const handleResetContext = async () => {
        if (!activeWorkspaceId || !activeConversationId || submitting) return;
        setError(null);
        try {
            await resetConversationContext(activeWorkspaceId, activeConversationId);
            await loadConversation(activeConversationId);
            pushToast({
                tone: "info",
                title: "Query context reset",
                message: "Previous QueryIR filters and follow-up state have been cleared.",
            });
        } catch (err) {
            setError(normalizeApiError(err, "Failed to reset conversation context."));
        }
    };

    const handleConfirmDelete = async () => {
        if (!deleteTarget || !activeWorkspaceId) return;
        try {
            await deleteConversation(activeWorkspaceId, deleteTarget.conversation_id);
            const wasActive = deleteTarget.conversation_id === activeConversationId;
            setDeleteTarget(null);
            await refreshWorkspaceData(activeWorkspaceId);
            if (wasActive) {
                setActiveConversationId(null);
                setConversationDetail(null);
                setMessages([]);
                setRevision(0);
                setLastResponse(null);
                setConversationState(null);
            }
            pushToast({ tone: "success", title: "Conversation deleted", message: "Removed from workspace history." });
        } catch (err) {
            setError(normalizeApiError(err, "Failed to delete conversation."));
            setDeleteTarget(null);
        }
    };

    const handleSubmit = async (questionText) => {
        const text = String(questionText ?? draft).trim();
        if (!text || submittingRef.current || !activeWorkspaceId) return;

        submittingRef.current = true;
        setSubmitting(true);
        setError(null);

        const idempotencyKey = `web_${Date.now()}_${Math.random().toString(36).slice(2, 9)}`;

        try {
            let cid = activeConversationId;
            let expectedRev = revision;
            if (!cid) {
                const created = await createConversation(activeWorkspaceId, {
                    preferredLanguage: preferredLanguage || null,
                });
                cid = created?.conversation?.conversation_id;
                expectedRev = created?.conversation?.current_revision ?? 0;
                if (cid) {
                    setActiveConversationId(cid);
                    setConversationDetail(created.conversation);
                }
            }

            const res = await sendConversationMessage(activeWorkspaceId, cid, text, {
                datasetId: selectedDatasetId || undefined,
                expectedRevision: expectedRev,
                idempotencyKey,
                preferredLanguage: preferredLanguage || undefined,
            });

            setDraft("");
            setLastResponse(res);

            if (res?.message_id) {
                setLivePayloads((prev) => ({ ...prev, [res.message_id]: res }));
            }

            // Always reload persisted history from backend after submission
            const [detailRes, stateRes] = await Promise.all([
                getConversation(activeWorkspaceId, cid, { limit: 200, offset: 0 }).catch(() => null),
                getConversationState(activeWorkspaceId, cid).catch(() => null),
            ]);
            if (detailRes?.conversation) {
                setConversationDetail(detailRes.conversation);
                setMessages(detailRes.conversation.messages || []);
                setRevision(detailRes.conversation.current_revision ?? 0);
            }
            if (stateRes) setConversationState(stateRes);
            refreshWorkspaceData(activeWorkspaceId);

            const isClarification = Boolean(res?.needs_clarification || res?.requires_clarification);
            if (res && res.success === false && !isClarification) {
                setError({
                    title: res.error_category === "sql_validation_failure"
                        ? "SQL Validation Rejected"
                        : res.error_category === "execution_timeout"
                            ? "Query Execution Timed Out"
                            : "Query Could Not Be Completed",
                    message: res.validation_error || res.message || "Query execution failed.",
                    technical: `category=${res.error_category || "unknown"} | stage=${res.stage || "unknown"} | request_id=${res.request_id || "—"}`,
                });
            }
        } catch (err) {
            setError(normalizeApiError(err, "Failed to process natural-language query."));
        } finally {
            submittingRef.current = false;
            setSubmitting(false);
        }
    };

    const hasDataset = datasets.length > 0 && !schemaMissing;
    const stateStale = Boolean(conversationState?.state_validation?.state_stale);
    const tables = schemaData?.tables || [];

    return (
        <div className="stack-3" style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0 }}>
            <div className={`drawer-backdrop ${drawerOpen ? "open" : ""}`} onClick={() => setDrawerOpen(false)} aria-hidden="true" />

            <div className="assistant-shell">
                {/* Conversation History Sidebar */}
                <aside className={`assistant-sidebar ${drawerOpen ? "open" : ""}`} aria-label="Conversations">
                    <div style={{ padding: "12px 14px", borderBottom: "1px solid var(--color-border)", display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                        <span className="font-semibold text-sm flex-row">
                            <IconHistory size={16} />
                            Conversations
                        </span>
                        <div className="flex-row" style={{ gap: 4 }}>
                            <Button size="sm" variant="primary" onClick={handleNewConversation} disabled={submitting || !activeWorkspaceId}>
                                <IconPlus size={14} /> New
                            </Button>
                            {drawerOpen && (
                                <Button size="sm" variant="ghost" className="btn-icon" onClick={() => setDrawerOpen(false)} aria-label="Close conversations">
                                    <IconClose size={16} />
                                </Button>
                            )}
                        </div>
                    </div>

                    <div className="conv-list">
                        {conversations.length === 0 ? (
                            <div className="text-xs text-subtle" style={{ padding: 16, textAlign: "center" }}>
                                No saved conversations in this workspace yet. Ask a question to start one automatically.
                            </div>
                        ) : (
                            conversations.map((conv) => {
                                const isActive = conv.conversation_id === activeConversationId;
                                return (
                                    <div key={conv.conversation_id} className={`conv-item ${isActive ? "active" : ""}`}>
                                        <button
                                            type="button"
                                            onClick={() => loadConversation(conv.conversation_id)}
                                            style={{ flex: 1, minWidth: 0, background: "none", border: "none", textAlign: "left", padding: 0, color: "inherit" }}
                                        >
                                            <div className="text-sm font-medium truncate">
                                                {truncateText(conv.title || conv.conversation_id, 28)}
                                            </div>
                                            <div className="text-xs text-subtle">
                                                Rev {conv.current_revision ?? 0}
                                                {conv.status === "needs_refresh" ? " · stale" : ""}
                                            </div>
                                        </button>
                                        <button
                                            type="button"
                                            className="btn btn-ghost btn-icon"
                                            style={{ width: 28, minHeight: 28, flexShrink: 0 }}
                                            aria-label={`Delete conversation ${conv.title || conv.conversation_id}`}
                                            onClick={() => setDeleteTarget(conv)}
                                        >
                                            <IconTrash size={13} />
                                        </button>
                                    </div>
                                );
                            })
                        )}
                    </div>
                </aside>

                {/* Main Conversation Panel */}
                <section className="assistant-main" aria-label="SQL Assistant workspace">
                    <div className="mobile-conv-bar">
                        <Button size="sm" variant="secondary" onClick={() => setDrawerOpen(true)}>
                            <IconHistory size={14} /> Conversations ({conversations.length})
                        </Button>
                        <Button size="sm" variant="primary" onClick={handleNewConversation} disabled={submitting}>
                            <IconPlus size={14} /> New Chat
                        </Button>
                    </div>

                    {/* Context Bar */}
                    <div className="assistant-context-bar">
                        <div className="flex-row flex-wrap" style={{ gap: 8 }}>
                            <span className="font-semibold text-sm">
                                {conversationDetail?.title || "New SQL Conversation"}
                            </span>
                            <Badge tone="neutral">
                                {activeWorkspace?.name || activeWorkspaceId || "No workspace"}
                            </Badge>
                            {activeConversationId && (
                                <Badge tone="primary" title={`Conversation ID: ${activeConversationId}`}>
                                    Rev {revision}
                                </Badge>
                            )}
                            {stateStale && <Badge tone="warning">Context Stale</Badge>}
                            {tables.length > 0 && (
                                <Badge tone="success">{tables.length} table(s)</Badge>
                            )}
                        </div>

                        <div className="flex-row flex-wrap" style={{ gap: 8 }}>
                            {datasets.length > 0 && (
                                <select
                                    className="topbar-select"
                                    aria-label="Scope query to dataset"
                                    value={selectedDatasetId}
                                    onChange={(e) => setSelectedDatasetId(e.target.value)}
                                    disabled={submitting}
                                >
                                    <option value="">All workspace tables</option>
                                    {datasets.map((d) => (
                                        <option key={d.dataset_id} value={d.dataset_id}>
                                            {d.table_name} ({d.original_filename})
                                        </option>
                                    ))}
                                </select>
                            )}
                            {activeConversationId && (
                                <Button size="sm" variant="secondary" onClick={handleResetContext} disabled={submitting}>
                                    <IconRefresh size={13} /> Reset Context
                                </Button>
                            )}
                        </div>
                    </div>

                    {stateStale && (
                        <div style={{ padding: "10px 16px 0" }}>
                            <ErrorBanner
                                tone="warning"
                                title="Schema Changed Since Last Turn"
                                message="One or more tables or relationships changed. Reset query context to avoid stale follow-up filters."
                                action={
                                    <Button size="sm" variant="secondary" onClick={handleResetContext}>
                                        Reset Context
                                    </Button>
                                }
                            />
                        </div>
                    )}

                    {healthStatus === "degraded" && (
                        <div style={{ padding: "10px 16px 0" }}>
                            <ErrorBanner
                                tone="warning"
                                title="Ollama Model Offline"
                                message="Live SQL generation requires the local Ollama service with Qwen 2.5 1.5B running. Existing persisted conversations remain viewable."
                            />
                        </div>
                    )}

                    {/* Message Stream */}
                    <div className="chat-stream" role="log" aria-live="polite">
                        {loadingConv ? (
                            <LoadingState label="Loading conversation history from backend…" />
                        ) : !hasDataset ? (
                            <EmptyState
                                icon={<IconUpload size={24} />}
                                title="Upload a dataset first"
                                description={`Workspace "${activeWorkspace?.name || activeWorkspaceId || "—"}" has no active datasets. Upload a CSV or Excel file to start asking questions in English or Telugu.`}
                                action={
                                    <Button variant="primary" onClick={() => onNavigate("#/datasets")}>
                                        <IconUpload size={15} /> Go to Datasets
                                    </Button>
                                }
                            />
                        ) : messages.length === 0 && !lastResponse && !submitting ? (
                            <div className="empty-state" style={{ margin: "auto" }}>
                                <div className="empty-state-icon">
                                    <IconAssistant size={24} />
                                </div>
                                <h2 className="empty-state-title">Ask your data in English or Telugu</h2>
                                <p className="empty-state-desc">
                                    Supports English, Telugu (తెలుగు), Mixed English–Telugu, and Transliterated Telugu. Follow-up questions preserve persistent QueryIR state.
                                </p>
                                <div className="quick-prompts">
                                    {SAMPLE_PROMPTS.map((p, idx) => (
                                        <button
                                            key={idx}
                                            type="button"
                                            className="quick-prompt-chip"
                                            onClick={() => setDraft(p.text)}
                                        >
                                            <Badge tone="neutral">{p.lang}</Badge>{" "}
                                            {p.text}
                                        </button>
                                    ))}
                                </div>
                            </div>
                        ) : (
                            <>
                                {messages.map((msg) => {
                                    if (msg.role === "user") {
                                        return (
                                            <div key={msg.message_id} className="chat-turn">
                                                <div className="chat-bubble-user">
                                                    <div style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                                                        {msg.original_message}
                                                    </div>
                                                    <div className="flex-row flex-wrap" style={{ marginTop: 6, gap: 6, fontSize: "0.7rem", opacity: 0.8 }}>
                                                        {msg.source_language && (
                                                            <span>{getLanguageLabel(msg.source_language)}</span>
                                                        )}
                                                        {msg.timestamp && <span>· {formatDateTime(msg.timestamp)}</span>}
                                                        {msg.query_revision > 0 && <span>· Rev {msg.query_revision}</span>}
                                                    </div>
                                                </div>
                                            </div>
                                        );
                                    }

                                    const live = livePayloads[msg.message_id];
                                    const status = msg.processing_status;
                                    const isClarification = status === "clarification_required";

                                    return (
                                        <div key={msg.message_id} className="chat-turn">
                                            <div className="chat-bubble-assistant">
                                                <div className="flex-between flex-wrap">
                                                    <div className="flex-row flex-wrap">
                                                        <span className="font-semibold text-sm">SQL Assistant</span>
                                                        {isClarification ? (
                                                            <Badge tone="warning">
                                                                <IconAlert size={11} /> Clarification Needed
                                                            </Badge>
                                                        ) : status === "completed" ? (
                                                            <Badge tone="success">Completed</Badge>
                                                        ) : status ? (
                                                            <Badge tone="neutral">{status}</Badge>
                                                        ) : null}
                                                        {msg.source_language && (
                                                            <Badge tone="primary">{getLanguageLabel(msg.source_language)}</Badge>
                                                        )}
                                                    </div>
                                                    {msg.timestamp && (
                                                        <span className="text-xs text-subtle">{formatDateTime(msg.timestamp)}</span>
                                                    )}
                                                </div>

                                                {live ? (
                                                    <>
                                                        {(live.needs_clarification || live.requires_clarification) && (
                                                            <ErrorBanner
                                                                tone="warning"
                                                                title="Clarification Needed"
                                                                message={live.confirmation_prompt || live.message}
                                                            />
                                                        )}
                                                        {live.generated_sql && (
                                                            <SQLDisplay
                                                                sql={live.generated_sql}
                                                                originalSql={live.original_generated_sql}
                                                                validations={live.validations}
                                                                validationError={live.validation_error}
                                                                execution={live.execution}
                                                                result={live.result}
                                                                stage={live.stage}
                                                            />
                                                        )}
                                                        <ExplanationCard
                                                            answer={live.answer}
                                                            explanation={live.explanation}
                                                            detectedLanguage={live.detected_language}
                                                            responseLanguage={live.response_language}
                                                            verification={live.verification}
                                                            execution={live.execution}
                                                            retryUsed={live.retry_used}
                                                            deterministicRepairUsed={live.deterministic_repair_used}
                                                            isFollowUp={live.is_follow_up}
                                                            processedQuery={live.processed_query}
                                                            originalQuestion={live.original_question}
                                                        />
                                                        {live.result && (
                                                            <ResultTable result={live.result} execution={live.execution} />
                                                        )}
                                                        {live.visualization && (
                                                            <Visualization visualization={live.visualization} />
                                                        )}
                                                    </>
                                                ) : (
                                                    <>
                                                        <p className="text-sm">{msg.original_message}</p>
                                                        {msg.generated_sql && (
                                                            <SQLDisplay
                                                                sql={msg.generated_sql}
                                                                execution={status === "completed" ? { success: true, row_count: msg.result_metadata?.row_count } : null}
                                                                result={msg.result_metadata ? { success: true, row_count: msg.result_metadata.row_count } : null}
                                                                defaultExpanded={false}
                                                            />
                                                        )}
                                                        {msg.result_metadata && (
                                                            <div className="text-xs text-muted">
                                                                Persisted metadata: {msg.result_metadata.row_count ?? 0} row(s) returned
                                                                {msg.result_metadata.result_type ? ` · type: ${msg.result_metadata.result_type}` : ""}
                                                                . (Full row values are not persisted in SQLite conversation history.)
                                                            </div>
                                                        )}
                                                    </>
                                                )}
                                            </div>
                                        </div>
                                    );
                                })}

                                {/* Render immediate non-persisted response (clarification or validation failure) */}
                                {lastResponse && !lastResponse.message_id && (
                                    <div className="chat-turn">
                                        <div className="chat-bubble-assistant">
                                            {(lastResponse.needs_clarification || lastResponse.requires_clarification) ? (
                                                <ErrorBanner
                                                    tone="warning"
                                                    title={`Clarification Required${lastResponse.clarification_type ? ` (${lastResponse.clarification_type})` : ""}`}
                                                    message={lastResponse.confirmation_prompt || lastResponse.message}
                                                />
                                            ) : lastResponse.generated_sql || lastResponse.validation_error ? (
                                                <SQLDisplay
                                                    sql={lastResponse.generated_sql}
                                                    originalSql={lastResponse.original_generated_sql}
                                                    validations={lastResponse.validations}
                                                    validationError={lastResponse.validation_error || lastResponse.message}
                                                    execution={lastResponse.execution}
                                                    result={lastResponse.result}
                                                    stage={lastResponse.stage}
                                                />
                                            ) : null}
                                        </div>
                                    </div>
                                )}

                                {submitting && (
                                    <div className="chat-turn">
                                        <div className="chat-bubble-assistant" style={{ flexDirection: "row", alignItems: "center", gap: 10 }}>
                                            <IconSpinner size={18} />
                                            <span className="text-sm text-muted">
                                                Processing language, updating QueryIR, generating & validating SQL…
                                            </span>
                                        </div>
                                    </div>
                                )}
                            </>
                        )}

                        {error && (
                            <div style={{ maxWidth: 960, width: "100%" }}>
                                <ErrorBanner error={error} onDismiss={() => setError(null)} />
                            </div>
                        )}
                        <div ref={streamEndRef} />
                    </div>

                    {/* Message Composer */}
                    <div className="chat-composer">
                        <form
                            onSubmit={(e) => {
                                e.preventDefault();
                                handleSubmit();
                            }}
                        >
                            <div className="composer-box">
                                <textarea
                                    className="composer-textarea"
                                    aria-label="Ask a natural-language SQL question"
                                    placeholder="Ask in English, Telugu (తెలుగు), Mixed English–Telugu, or Transliterated Telugu… (Ctrl+Enter to send)"
                                    value={draft}
                                    onChange={(e) => setDraft(e.target.value)}
                                    onKeyDown={(e) => {
                                        if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                                            e.preventDefault();
                                            handleSubmit();
                                        }
                                    }}
                                    rows={2}
                                    disabled={submitting || !hasDataset}
                                />
                                <div className="composer-toolbar">
                                    <label className="flex-row text-xs text-muted" style={{ gap: 6 }}>
                                        <IconGlobe size={14} />
                                        <span>Response:</span>
                                        <select
                                            className="select"
                                            style={{ width: "auto", padding: "3px 8px", fontSize: "0.75rem" }}
                                            aria-label="Response language preference"
                                            value={preferredLanguage}
                                            onChange={(e) => setPreferredLanguage(e.target.value)}
                                            disabled={submitting}
                                        >
                                            {RESPONSE_LANGUAGE_OPTIONS.map((opt) => (
                                                <option key={opt.value || "auto"} value={opt.value}>
                                                    {opt.label}
                                                </option>
                                            ))}
                                        </select>
                                    </label>
                                    <Button
                                        type="submit"
                                        variant="primary"
                                        size="sm"
                                        disabled={submitting || !hasDataset || !draft.trim()}
                                    >
                                        {submitting ? <IconSpinner size={14} /> : <IconSend size={14} />}
                                        {submitting ? "Generating…" : "Send Query"}
                                    </Button>
                                </div>
                            </div>
                        </form>
                    </div>
                </section>
            </div>

            <Modal
                open={Boolean(deleteTarget)}
                onClose={() => setDeleteTarget(null)}
                title="Delete Conversation"
                footer={
                    <>
                        <Button variant="secondary" onClick={() => setDeleteTarget(null)}>Cancel</Button>
                        <Button variant="danger" onClick={handleConfirmDelete}>Delete</Button>
                    </>
                }
            >
                <p className="text-sm">
                    Permanently delete conversation{" "}
                    <strong>{deleteTarget?.title || deleteTarget?.conversation_id}</strong> and its persisted messages from workspace{" "}
                    <strong>{activeWorkspace?.name || activeWorkspaceId}</strong>?
                </p>
            </Modal>
        </div>
    );
}
