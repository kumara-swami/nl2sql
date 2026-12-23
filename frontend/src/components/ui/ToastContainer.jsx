import { IconAlert, IconCheck, IconClose, IconInfo } from "../Icons";

export default function ToastContainer({ toasts = [], onDismiss }) {
    if (!toasts.length) return null;

    const getIcon = (tone) => {
        if (tone === "success") return <IconCheck size={17} style={{ color: "var(--color-success-600)" }} />;
        if (tone === "danger") return <IconAlert size={17} style={{ color: "var(--color-danger-600)" }} />;
        if (tone === "warning") return <IconAlert size={17} style={{ color: "#d97706" }} />;
        return <IconInfo size={17} style={{ color: "var(--color-accent-600)" }} />;
    };

    return (
        <div className="toast-container" aria-live="polite" aria-atomic="false">
            {toasts.map((toast) => (
                <div key={toast.id} className={`toast toast-${toast.tone || "info"}`} role="status">
                    <span style={{ flexShrink: 0, marginTop: 1 }}>{getIcon(toast.tone)}</span>
                    <div style={{ flex: 1, minWidth: 0 }}>
                        {toast.title && <div className="font-semibold" style={{ marginBottom: 2 }}>{toast.title}</div>}
                        <div className="text-muted text-sm">{toast.message}</div>
                    </div>
                    <button
                        type="button"
                        className="btn btn-ghost btn-icon"
                        style={{ width: 26, minHeight: 26 }}
                        onClick={() => onDismiss(toast.id)}
                        aria-label="Close notification"
                    >
                        <IconClose size={14} />
                    </button>
                </div>
            ))}
        </div>
    );
}
