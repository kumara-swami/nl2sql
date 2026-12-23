import { useState } from "react";
import { IconAlert, IconInfo } from "../Icons";

export default function ErrorBanner({
    error,
    title,
    message,
    tone = "danger",
    onDismiss,
    action,
}) {
    const [showDiag, setShowDiag] = useState(false);

    const resolvedTitle = title || error?.title || "Something went wrong";
    const resolvedMessage = message || error?.message || (typeof error === "string" ? error : "An unexpected error occurred.");
    const technical = error?.technical || null;

    if (!resolvedMessage) return null;

    return (
        <div className={`alert alert-${tone}`} role="alert">
            <span style={{ marginTop: 2, flexShrink: 0 }}>
                {tone === "info" ? <IconInfo size={18} /> : <IconAlert size={18} />}
            </span>
            <div className="alert-body">
                <div className="alert-title">{resolvedTitle}</div>
                <p>{resolvedMessage}</p>
                {technical && (
                    <div>
                        <button
                            type="button"
                            className="diag-toggle"
                            onClick={() => setShowDiag((v) => !v)}
                            aria-expanded={showDiag}
                        >
                            {showDiag ? "Hide technical details" : "Show technical details"}
                        </button>
                        {showDiag && <div className="diag-box">{technical}</div>}
                    </div>
                )}
            </div>
            {(action || onDismiss) && (
                <div className="flex-row" style={{ flexShrink: 0 }}>
                    {action}
                    {onDismiss && (
                        <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            onClick={onDismiss}
                            aria-label="Dismiss message"
                        >
                            Dismiss
                        </button>
                    )}
                </div>
            )}
        </div>
    );
}
