import { useMemo, useState } from "react";
import { tokenizeSql } from "../utils/formatters";
import { IconAlert, IconCheck, IconChevronDown, IconChevronRight, IconCode, IconCopy } from "./Icons";

export default function SQLDisplay({
    sql,
    originalSql = null,
    validations = null,
    validationError = null,
    execution = null,
    result = null,
    stage = null,
    title = "Generated SQL",
    defaultExpanded = true,
}) {
    const [expanded, setExpanded] = useState(defaultExpanded);
    const [copied, setCopied] = useState(false);
    const [showOriginal, setShowOriginal] = useState(false);

    const activeSql = showOriginal && originalSql ? originalSql : sql;
    const tokens = useMemo(() => tokenizeSql(activeSql || ""), [activeSql]);

    if (!sql && !validationError) return null;

    // Explicitly derive the 4 pipeline stages from actual backend fields
    const isGenerated = Boolean(sql);
    const hasValidationObj = validations && typeof validations === "object" && Object.keys(validations).length > 0;
    const validationPassed = hasValidationObj
        ? (validations.read_only !== false &&
            Object.entries(validations).every(([k, v]) => (k === "read_only" ? v !== false : v?.valid !== false)))
        : (validationError ? false : (execution ? true : null));

    const executionRan = Boolean(execution);
    const executionSucceeded = executionRan ? Boolean(execution.success) : (result?.success ? true : null);
    const resultsReturned = executionSucceeded ? (result?.row_count ?? execution?.row_count ?? 0) : null;

    const handleCopy = async () => {
        if (!activeSql) return;
        try {
            await navigator.clipboard.writeText(activeSql);
            setCopied(true);
            setTimeout(() => setCopied(false), 1800);
        } catch {
            // Fallback for older/non-HTTPS contexts
            const ta = document.createElement("textarea");
            ta.value = activeSql;
            document.body.appendChild(ta);
            ta.select();
            document.execCommand("copy");
            document.body.removeChild(ta);
            setCopied(true);
            setTimeout(() => setCopied(false), 1800);
        }
    };

    const validationEntries = hasValidationObj
        ? Object.entries(validations).map(([name, val]) => {
            if (name === "read_only") {
                return { name: "read-only", valid: Boolean(val), error: val ? null : "Must be read-only SELECT" };
            }
            return {
                name,
                valid: val?.valid !== false,
                error: val?.error || (Array.isArray(val?.violations) ? val.violations[0] : null),
            };
        })
        : [];

    const stagePill = (label, state) => {
        const cls = state === true ? "pass" : state === false ? "fail" : "pending";
        return (
            <span className={`sql-stage ${cls}`}>
                {state === true ? <IconCheck size={11} /> : state === false ? <IconAlert size={11} /> : null}
                {label}
            </span>
        );
    };

    return (
        <div className="sql-card" aria-label={title}>
            <div className="sql-card-header">
                <div className="sql-card-title">
                    <IconCode size={15} />
                    <span>{title}</span>
                    {validationPassed === false && (
                        <span className="sql-stage fail">Not Executed</span>
                    )}
                </div>
                <div className="sql-actions">
                    {originalSql && originalSql !== sql && (
                        <button
                            type="button"
                            className="sql-action-btn"
                            onClick={() => setShowOriginal((v) => !v)}
                        >
                            {showOriginal ? "Show Final SQL" : "Compare Original"}
                        </button>
                    )}
                    {activeSql && (
                        <button type="button" className="sql-action-btn" onClick={handleCopy}>
                            {copied ? <IconCheck size={13} /> : <IconCopy size={13} />}
                            {copied ? "Copied" : "Copy"}
                        </button>
                    )}
                    <button
                        type="button"
                        className="sql-action-btn"
                        onClick={() => setExpanded((v) => !v)}
                        aria-expanded={expanded}
                    >
                        {expanded ? <IconChevronDown size={13} /> : <IconChevronRight size={13} />}
                        {expanded ? "Collapse" : "Expand"}
                    </button>
                </div>
            </div>

            <div className="sql-pipeline-bar" aria-label="SQL processing pipeline status">
                {stagePill(isGenerated ? "1. SQL Generated" : "1. No SQL", isGenerated)}
                {stagePill(
                    validationPassed === true
                        ? "2. Validation Passed"
                        : validationPassed === false
                            ? "2. Validation Rejected"
                            : "2. Validation Pending",
                    validationPassed
                )}
                {stagePill(
                    executionSucceeded === true
                        ? "3. Executed"
                        : executionSucceeded === false
                            ? "3. Execution Failed"
                            : "3. Not Executed",
                    executionSucceeded
                )}
                {stagePill(
                    resultsReturned !== null
                        ? `4. ${resultsReturned.toLocaleString()} Row(s) Returned`
                        : "4. No Results",
                    resultsReturned !== null ? true : null
                )}
            </div>

            {expanded && (
                <>
                    {activeSql ? (
                        <pre className="sql-code">
                            <code>
                                {tokens.map((tok, i) =>
                                    tok.kind === "plain" ? (
                                        tok.text
                                    ) : (
                                        <span key={i} className={`sql-tok-${tok.kind}`}>
                                            {tok.text}
                                        </span>
                                    )
                                )}
                            </code>
                        </pre>
                    ) : (
                        <div className="sql-code" style={{ color: "#94a3b8" }}>
                            No SQL statement was produced.
                        </div>
                    )}

                    {(validationError || validationEntries.length > 0) && (
                        <div
                            style={{
                                padding: "0.7rem 1rem",
                                background: "#111827",
                                borderTop: "1px solid #334155",
                                display: "flex",
                                flexDirection: "column",
                                gap: "0.5rem",
                            }}
                        >
                            {validationEntries.length > 0 && (
                                <div className="flex-row flex-wrap" style={{ gap: 6 }}>
                                    {validationEntries.map((entry) => (
                                        <span
                                            key={entry.name}
                                            className={`sql-stage ${entry.valid ? "pass" : "fail"}`}
                                            title={entry.error || `${entry.name} check passed`}
                                        >
                                            {entry.valid ? <IconCheck size={10} /> : <IconAlert size={10} />}
                                            {entry.name}
                                        </span>
                                    ))}
                                </div>
                            )}
                            {validationError && (
                                <p style={{ fontSize: "0.8rem", color: "#fca5a5" }}>
                                    <strong>Validation error{stage ? ` (${stage})` : ""}:</strong> {validationError}
                                </p>
                            )}
                        </div>
                    )}
                </>
            )}
        </div>
    );
}
