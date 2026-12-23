import { getLanguageLabel } from "../utils/formatters";
import { IconAlert, IconGlobe, IconInfo } from "./Icons";
import Badge from "./ui/Badge";

export default function ExplanationCard({
    answer = null,
    explanation = null,
    detectedLanguage = null,
    responseLanguage = null,
    verification = null,
    execution = null,
    retryUsed = false,
    deterministicRepairUsed = false,
    isFollowUp = false,
    processedQuery = null,
    originalQuestion = null,
}) {
    const hasContent = Boolean(answer?.answer || explanation?.explanation || detectedLanguage);
    if (!hasContent) return null;

    const warnings = [];
    if (verification?.status === "integrity_checked_semantics_unproven") {
        warnings.push("Result integrity was checked; semantic correctness is not independently proven.");
    }
    if (Array.isArray(verification?.warnings)) {
        warnings.push(...verification.warnings);
    }
    if (execution?.truncated) {
        warnings.push(`Results were capped at ${execution.row_limit || "the configured"} row limit.`);
    }

    const showNormalized =
        processedQuery &&
        originalQuestion &&
        processedQuery.trim().toLowerCase() !== originalQuestion.trim().toLowerCase();

    return (
        <div className="stack-3">
            {/* Language & Query Metadata */}
            <div className="flex-row flex-wrap" style={{ gap: 6 }}>
                {detectedLanguage && (
                    <Badge tone="primary" title="Backend-detected input language">
                        <IconGlobe size={12} />
                        Input: {getLanguageLabel(detectedLanguage)}
                    </Badge>
                )}
                {responseLanguage && (
                    <Badge tone="neutral" title="Resolved response language from backend">
                        Response: {getLanguageLabel(responseLanguage)}
                    </Badge>
                )}
                {isFollowUp && <Badge tone="info">Follow-up Turn</Badge>}
                {retryUsed && <Badge tone="warning">Correction Retry Used</Badge>}
                {deterministicRepairUsed && <Badge tone="warning">AST Repair Applied</Badge>}
                {execution?.execution_time_ms !== undefined && execution?.execution_time_ms !== null && (
                    <Badge tone="neutral">{Number(execution.execution_time_ms).toFixed(1)} ms</Badge>
                )}
            </div>

            {showNormalized && (
                <div className="text-xs text-muted" style={{ background: "var(--color-bg-subtle)", padding: "0.45rem 0.7rem", borderRadius: "var(--radius-sm)", border: "1px solid var(--color-border)" }}>
                    <strong>Normalized query (backend):</strong> {processedQuery}
                </div>
            )}

            {/* Backend Answer Summary */}
            {answer?.answer && (
                <div
                    className={`alert ${answer.success === false ? "alert-warning" : "alert-success"}`}
                    style={{ background: answer.success === false ? "var(--color-warning-50)" : "var(--color-surface)", borderColor: answer.success === false ? "var(--color-warning-border)" : "var(--color-border)", color: "var(--color-text)" }}
                >
                    <IconInfo size={18} style={{ color: "var(--color-primary-600)", flexShrink: 0, marginTop: 2 }} />
                    <div className="alert-body">
                        <div className="text-xs font-semibold text-subtle" style={{ textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 3 }}>
                            Result Summary (Backend)
                        </div>
                        <p style={{ fontWeight: 500 }}>{answer.answer}</p>
                    </div>
                </div>
            )}

            {/* Backend SQL Explanation */}
            {explanation?.explanation && (
                <div
                    style={{
                        background: "var(--color-surface-muted)",
                        border: "1px solid var(--color-border)",
                        borderRadius: "var(--radius-md)",
                        padding: "var(--space-3) var(--space-4)",
                    }}
                >
                    <div className="flex-between" style={{ marginBottom: 4 }}>
                        <span className="text-xs font-semibold text-subtle" style={{ textTransform: "uppercase", letterSpacing: "0.04em" }}>
                            SQL Explanation (Backend)
                        </span>
                        {explanation.language && (
                            <span className="text-xs text-subtle">{getLanguageLabel(explanation.language)}</span>
                        )}
                    </div>
                    <p className={`text-sm ${explanation.success === false ? "text-danger" : "text-muted"}`}>
                        {explanation.explanation}
                    </p>
                </div>
            )}

            {/* Warnings */}
            {warnings.length > 0 && (
                <div className="alert alert-warning" role="status">
                    <IconAlert size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                    <div className="alert-body">
                        <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
                            {warnings.map((w, i) => (
                                <li key={i}>{w}</li>
                            ))}
                        </ul>
                    </div>
                </div>
            )}
        </div>
    );
}
