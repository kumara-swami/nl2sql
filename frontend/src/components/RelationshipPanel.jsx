import { useState } from "react";

function RelationshipPanel({
    relationships = [],
    alternativePaths = [],
    onConfirm,
    onReject,
}) {
    const [busyId, setBusyId] = useState(null);

    if ((!relationships || relationships.length === 0) && (!alternativePaths || alternativePaths.length === 0)) {
        return null;
    }

    const handleAction = async (relationshipId, fn) => {
        if (!fn || !relationshipId) return;
        try {
            setBusyId(relationshipId);
            await fn(relationshipId);
        } finally {
            setBusyId(null);
        }
    };

    return (
        <section className="card">
            <h2>Schema Relationships</h2>

            {alternativePaths && alternativePaths.length > 0 && (
                <div style={{ marginBottom: "1rem" }}>
                    <p className="error">
                        Multiple JOIN paths are available. Confirm or reject relationships to resolve ambiguity:
                    </p>
                    <ul>
                        {alternativePaths.map((path, idx) => (
                            <li key={idx}>
                                Path {idx + 1}:{" "}
                                {Array.isArray(path)
                                    ? path.map((step) => step.on || `${step.source_table} = ${step.target_table}`).join(" -> ")
                                    : String(path)}
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {relationships && relationships.length > 0 && (
                <div>
                    {relationships.map((rel) => {
                        const relId = rel.relationship_id;
                        const status = rel.status || (rel.verified ? "confirmed" : "suggested");
                        const scoreText =
                            typeof rel.confidence_score === "number"
                                ? `${Math.round(rel.confidence_score * 100)}%`
                                : (rel.confidence || "unknown");

                        return (
                            <div
                                key={relId}
                                style={{
                                    borderBottom: "1px solid #e2e8f0",
                                    padding: "0.6rem 0",
                                }}
                            >
                                <p>
                                    <strong>
                                        {rel.source_table}.{rel.source_column} ↔ {rel.target_table}.{rel.target_column}
                                    </strong>{" "}
                                    <span>({status}, confidence: {scoreText})</span>
                                </p>

                                {Array.isArray(rel.evidence) && rel.evidence.length > 0 && (
                                    <ul>
                                        {rel.evidence.slice(0, 4).map((item, i) => (
                                            <li key={i}>{item}</li>
                                        ))}
                                    </ul>
                                )}

                                {status === "suggested" && (
                                    <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.4rem" }}>
                                        <button
                                            onClick={() => handleAction(relId, onConfirm)}
                                            disabled={busyId === relId}
                                        >
                                            Confirm Relationship
                                        </button>
                                        <button
                                            onClick={() => handleAction(relId, onReject)}
                                            disabled={busyId === relId}
                                        >
                                            Reject
                                        </button>
                                    </div>
                                )}
                            </div>
                        );
                    })}
                </div>
            )}
        </section>
    );
}

export default RelationshipPanel;
