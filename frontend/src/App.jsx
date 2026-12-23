import { useEffect, useState } from "react";

import DatasetUpload from "./components/DatasetUpload";
import QueryInput from "./components/QueryInput";
import SQLDisplay from "./components/SQLDisplay";
import ResultTable from "./components/ResultTable";
import ExplanationCard from "./components/ExplanationCard";
import Visualization from "./components/Visualization";
import RelationshipPanel from "./components/RelationshipPanel";

import {
    confirmRelationship,
    createConversation,
    deleteConversation,
    getConversation,
    getRelationships,
    getSchema,
    listConversations,
    processQuery,
    rejectRelationship,
    resetConversationContext,
    sendConversationMessage
} from "./services/api";


function App() {

    const [datasetInfo, setDatasetInfo] = useState(null);
    const [relationships, setRelationships] = useState([]);
    const [conversations, setConversations] = useState([]);
    const [activeConversationId, setActiveConversationId] = useState(null);
    const [conversationMessages, setConversationMessages] = useState([]);
    const [conversationRevision, setConversationRevision] = useState(0);
    const [queryResult, setQueryResult] = useState(null);
    const [loading, setLoading] = useState(false);
    const [checkingDataset, setCheckingDataset] = useState(true);
    const [error, setError] = useState("");
    const [preferredLanguage, setPreferredLanguage] = useState("");

    const refreshRelationships = async (wsId = "default") => {
        try {
            const relData = await getRelationships(wsId);
            setRelationships(relData.relationships || []);
        } catch {
            setRelationships([]);
        }
    };

    const refreshConversations = async (wsId = "default", selectId = undefined) => {
        try {
            const data = await listConversations(wsId);
            const items = data.conversations || [];
            setConversations(items);
            let targetId = selectId;
            if (targetId === undefined) {
                targetId = items[0]?.conversation_id || null;
            }
            if (targetId) {
                const detail = await getConversation(wsId, targetId);
                setActiveConversationId(targetId);
                setConversationMessages(detail.conversation?.messages || []);
                setConversationRevision(detail.conversation?.current_revision || 0);
            } else {
                setActiveConversationId(null);
                setConversationMessages([]);
                setConversationRevision(0);
            }
        } catch {
            setConversations([]);
        }
    };


    /*
     * Check whether a dataset database
     * already exists when the application starts.
     */
    useEffect(() => {

        const checkExistingDataset = async () => {

            try {

                setCheckingDataset(true);
                setError("");

                const schemaData = await getSchema();

                if (
                    schemaData.success &&
                    schemaData.tables?.length > 0
                ) {

                    const firstTableName = schemaData.tables[0];
                    const firstTable =
                        schemaData.schema?.[firstTableName];
                    const totalColumns = schemaData.tables.reduce(
                        (sum, tbl) =>
                            sum +
                            (schemaData.schema?.[tbl]?.columns?.length || 0),
                        0
                    );

                    setDatasetInfo({
                        filename:
                            "Previously uploaded dataset",
                        workspaceId:
                            schemaData.workspace_id || "default",
                        tables: schemaData.tables,

                        dataset: {
                            rows: null,

                            columns:
                                totalColumns ||
                                firstTable?.columns?.length ||
                                0
                        },

                        existing: true
                    });

                    const wsId = schemaData.workspace_id || "default";
                    await refreshRelationships(wsId);
                    try {
                        const convList = await listConversations(wsId);
                        const convItems = convList.conversations || [];
                        setConversations(convItems);
                        const firstCid = convItems[0]?.conversation_id || null;
                        if (firstCid) {
                            const detail = await getConversation(wsId, firstCid);
                            setActiveConversationId(firstCid);
                            setConversationMessages(detail.conversation?.messages || []);
                            setConversationRevision(detail.conversation?.current_revision || 0);
                        }
                    } catch {
                        setConversations([]);
                    }
                }

            } catch (error) {

                /*
                 * A 404 means there is no dataset
                 * database yet.
                 */
                if (
                    error.response?.status !== 404
                ) {

                    setError(
                        "Unable to check the existing dataset."
                    );
                }

            } finally {

                setCheckingDataset(false);

            }
        };


        checkExistingDataset();

    }, []);


    /*
     * Called after a new dataset is uploaded.
     */
    const handleUploadSuccess = (data) => {

        setDatasetInfo({
            ...data,
            workspaceId: data.workspace_id || "default",
            tables: data.table_name ? [data.table_name] : undefined,
            existing: false
        });

        setQueryResult(null);
        setError("");
        const wsId = data.workspace_id || "default";
        refreshRelationships(wsId);
        refreshConversations(wsId);

    };

    const handleNewConversation = async () => {
        const wsId = datasetInfo?.workspaceId || "default";
        try {
            setError("");
            const res = await createConversation(wsId);
            const cid = res.conversation?.conversation_id;
            await refreshConversations(wsId, cid);
            setQueryResult(null);
        } catch (err) {
            setError(err.response?.data?.detail || err.message || "Failed to create conversation.");
        }
    };

    const handleSelectConversation = async (cid) => {
        const wsId = datasetInfo?.workspaceId || "default";
        try {
            setError("");
            const detail = await getConversation(wsId, cid);
            setActiveConversationId(cid);
            setConversationMessages(detail.conversation?.messages || []);
            setConversationRevision(detail.conversation?.current_revision || 0);
            setQueryResult(null);
        } catch (err) {
            setError(err.response?.data?.detail || err.message || "Failed to load conversation.");
        }
    };

    const handleResetConversationContext = async () => {
        const wsId = datasetInfo?.workspaceId || "default";
        if (!activeConversationId) return;
        try {
            setError("");
            await resetConversationContext(wsId, activeConversationId);
            await refreshConversations(wsId, activeConversationId);
            setQueryResult(null);
        } catch (err) {
            setError(err.response?.data?.detail || err.message || "Failed to reset query context.");
        }
    };

    const handleDeleteConversation = async (cid) => {
        const wsId = datasetInfo?.workspaceId || "default";
        try {
            setError("");
            await deleteConversation(wsId, cid);
            const remaining = conversations.filter((c) => c.conversation_id !== cid);
            await refreshConversations(wsId, remaining[0]?.conversation_id || null);
            if (cid === activeConversationId) {
                setQueryResult(null);
            }
        } catch (err) {
            setError(err.response?.data?.detail || err.message || "Failed to delete conversation.");
        }
    };

    const handleConfirmRelationship = async (relationshipId) => {
        const wsId = datasetInfo?.workspaceId || "default";
        try {
            setError("");
            await confirmRelationship(wsId, relationshipId);
            await refreshRelationships(wsId);
        } catch (err) {
            setError(
                err.response?.data?.detail ||
                err.message ||
                "Failed to confirm relationship."
            );
        }
    };

    const handleRejectRelationship = async (relationshipId) => {
        const wsId = datasetInfo?.workspaceId || "default";
        try {
            setError("");
            await rejectRelationship(wsId, relationshipId);
            await refreshRelationships(wsId);
        } catch (err) {
            setError(
                err.response?.data?.detail ||
                err.message ||
                "Failed to reject relationship."
            );
        }
    };


    /*
     * Send natural-language question
     * to the FastAPI backend (using persistent conversation when active).
     */
    const handleQuery = async (query) => {
        if (loading) {
            return;
        }
        const wsId = datasetInfo?.workspaceId || "default";
        const idempotencyKey = `web_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

        try {

            setLoading(true);
            setError("");

            let cid = activeConversationId;
            let currentRev = conversationRevision;
            if (!cid) {
                const created = await createConversation(wsId, null, preferredLanguage || null);
                cid = created.conversation?.conversation_id || null;
                currentRev = created.conversation?.current_revision || 0;
                if (cid) {
                    setActiveConversationId(cid);
                }
            }

            const data = cid
                ? await sendConversationMessage(wsId, cid, query, {
                    expectedRevision: currentRev,
                    idempotencyKey,
                    preferredLanguage: preferredLanguage || undefined
                })
                : await processQuery(
                    query,
                    datasetInfo?.workspaceId
                        ? {
                            workspaceId: datasetInfo.workspaceId,
                            preferredLanguage: preferredLanguage || undefined
                        }
                        : { preferredLanguage: preferredLanguage || undefined }
                );

            setQueryResult(data);
            if (cid) {
                await refreshConversations(wsId, cid);
            }

            if (data && data.success === false && !data.needs_clarification && !data.requires_clarification) {
                setError(
                    data.validation_error ||
                    data.message ||
                    "Query could not be executed."
                );
            }

        } catch (error) {

            setError(
                error.response?.data?.detail ||
                error.message ||
                "Query processing failed."
            );

        } finally {

            setLoading(false);

        }
    };


    return (

        <div className="app">

            {/* =========================
                HEADER
            ========================== */}

            <header className="header">

                <h1>
                    NL-to-SQL System
                </h1>

                <p>
                    Query your dataset using natural language
                </p>

            </header>


            {/* =========================
                MAIN CONTENT
            ========================== */}

            <main className="container">


                {/* =========================
                    DATASET UPLOAD
                ========================== */}

                <DatasetUpload
                    onUploadSuccess={
                        handleUploadSuccess
                    }
                />


                {/* =========================
                    CHECKING DATASET
                ========================== */}

                {checkingDataset && (

                    <section className="card">

                        <p>
                            Checking for an existing dataset...
                        </p>

                    </section>

                )}


                {/* =========================
                    DATASET INFORMATION
                ========================== */}

                {datasetInfo &&
                    !checkingDataset && (

                    <section className="card">

                        <h2>
                            Dataset Information
                        </h2>


                        {datasetInfo.existing ? (

                            <>
                                <p>
                                    Dataset database is
                                    already available.
                                </p>

                                <p>
                                    Table(s):{" "}
                                    <strong>
                                        {
                                            datasetInfo.tables?.join(", ") ||
                                            datasetInfo.table_name ||
                                            "dataset"
                                        }
                                    </strong>
                                </p>

                                <p>
                                    Columns:{" "}
                                    <strong>
                                        {
                                            datasetInfo
                                                .dataset
                                                ?.columns
                                        }
                                    </strong>
                                </p>

                                <p>
                                    You can continue asking
                                    questions without
                                    uploading the dataset
                                    again.
                                </p>
                            </>

                        ) : (

                            <>
                                <p>
                                    File:{" "}
                                    <strong>
                                        {
                                            datasetInfo
                                                .filename
                                        }
                                    </strong>
                                </p>

                                <p>
                                    Rows:{" "}
                                    <strong>
                                        {
                                            datasetInfo
                                                .dataset
                                                ?.rows
                                        }
                                    </strong>
                                </p>

                                <p>
                                    Columns:{" "}
                                    <strong>
                                        {
                                            datasetInfo
                                                .dataset
                                                ?.columns
                                        }
                                    </strong>
                                </p>
                            </>

                        )}

                    </section>

                )}


                {datasetInfo &&
                    !checkingDataset && (
                    <RelationshipPanel
                        relationships={
                            relationships.length > 0
                                ? relationships
                                : (queryResult?.relationships || [])
                        }
                        alternativePaths={queryResult?.alternative_paths || []}
                        onConfirm={handleConfirmRelationship}
                        onReject={handleRejectRelationship}
                    />
                )}


                {datasetInfo &&
                    !checkingDataset && (
                    <section className="card">
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
                            <h2>Conversations</h2>
                            <div style={{ display: "flex", gap: "0.5rem" }}>
                                <button type="button" onClick={handleNewConversation} disabled={loading}>
                                    New Conversation
                                </button>
                                {activeConversationId && (
                                    <button type="button" onClick={handleResetConversationContext} disabled={loading}>
                                        Reset Query Context
                                    </button>
                                )}
                            </div>
                        </div>

                        {conversations.length > 0 && (
                            <div style={{ display: "flex", flexWrap: "wrap", gap: "0.4rem", marginTop: "0.6rem" }}>
                                {conversations.map((conv) => (
                                    <div key={conv.conversation_id} style={{ display: "inline-flex", alignItems: "center", gap: "0.25rem" }}>
                                        <button
                                            type="button"
                                            onClick={() => handleSelectConversation(conv.conversation_id)}
                                            disabled={loading}
                                            style={{
                                                fontWeight: conv.conversation_id === activeConversationId ? "bold" : "normal"
                                            }}
                                        >
                                            {conv.title || conv.conversation_id} (rev {conv.current_revision})
                                        </button>
                                        <button
                                            type="button"
                                            aria-label={`Delete ${conv.conversation_id}`}
                                            onClick={() => handleDeleteConversation(conv.conversation_id)}
                                            disabled={loading}
                                        >
                                            x
                                        </button>
                                    </div>
                                ))}
                            </div>
                        )}

                        {conversationMessages.length > 0 && (
                            <div style={{ marginTop: "0.8rem", maxHeight: "220px", overflowY: "auto", borderTop: "1px solid #e2e8f0", paddingTop: "0.5rem" }}>
                                {conversationMessages.map((msg) => (
                                    <div key={msg.message_id} style={{ marginBottom: "0.45rem" }}>
                                        <strong>{msg.role === "user" ? "You" : (msg.role === "assistant" ? "Assistant" : "System")}:</strong>{" "}
                                        <span>{msg.original_message}</span>
                                        {msg.generated_sql && (
                                            <div style={{ fontSize: "0.82rem", color: "#475569", marginTop: "0.15rem" }}>
                                                <code>{msg.generated_sql}</code>
                                            </div>
                                        )}
                                    </div>
                                ))}
                            </div>
                        )}
                    </section>
                )}

                {/* =========================
                    NATURAL LANGUAGE QUESTION
                ========================== */}

                <QueryInput
                    onQuery={handleQuery}
                    loading={loading}
                    disabled={
                        checkingDataset ||
                        !datasetInfo
                    }
                    preferredLanguage={preferredLanguage}
                    onLanguageChange={setPreferredLanguage}
                />


                {/* =========================
                    CLARIFICATION NOTICE
                ========================== */}

                {queryResult && (queryResult.needs_clarification || queryResult.requires_clarification) && (

                    <section className="card">

                        <h2>Clarification Needed</h2>

                        <p>
                            {queryResult.confirmation_prompt || queryResult.message}
                        </p>

                        {queryResult.clarification_type && (
                            <p>
                                <strong>Reason:</strong> {queryResult.clarification_type}
                            </p>
                        )}

                    </section>

                )}


                {/* =========================
                    GENERAL ERROR
                ========================== */}

                {error && !(queryResult && (queryResult.needs_clarification || queryResult.requires_clarification)) && (

                    <section className="card">

                        <p className="error">
                            {error}
                        </p>

                    </section>

                )}


                {/* =========================
                    QUERY RESULTS
                ========================== */}

                {queryResult && queryResult.success && (

                    <>

                        {/* Generated SQL */}

                        <SQLDisplay
                            sql={
                                queryResult.generated_sql
                            }
                        />


                        {/* Language & Answer Summary */}

                        {(queryResult.detected_language || queryResult.answer?.answer) && (
                            <section className="card">
                                {queryResult.detected_language && (
                                    <p style={{ fontSize: "0.85rem", color: "#475569", marginBottom: "0.35rem" }}>
                                        <strong>Detected Language:</strong> {queryResult.detected_language}
                                        {queryResult.response_language ? ` | Response: ${queryResult.response_language}` : ""}
                                    </p>
                                )}
                                {queryResult.answer?.answer && (
                                    <p>{queryResult.answer.answer}</p>
                                )}
                            </section>
                        )}

                        {/* SQL Explanation */}

                        <ExplanationCard
                            explanation={
                                queryResult.explanation
                            }
                        />


                        {/* Result Table */}

                        <ResultTable
                            result={
                                queryResult.result
                            }
                        />


                        {/* Chart / Visualization */}

                        <Visualization
                            visualization={
                                queryResult.visualization
                            }
                        />

                    </>

                )}

            </main>

        </div>

    );
}


export default App;