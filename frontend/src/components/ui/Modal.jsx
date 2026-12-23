import { useEffect, useRef } from "react";
import { IconClose } from "../Icons";

export default function Modal({
    open,
    onClose,
    title,
    children,
    footer,
    size = "md",
}) {
    const panelRef = useRef(null);

    useEffect(() => {
        if (!open) return;
        const prevActive = document.activeElement;
        const onKeyDown = (e) => {
            if (e.key === "Escape") {
                e.stopPropagation();
                onClose?.();
            }
        };
        document.addEventListener("keydown", onKeyDown);
        document.body.style.overflow = "hidden";
        // Focus first interactive element or panel
        setTimeout(() => {
            const focusable = panelRef.current?.querySelector(
                "button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])"
            );
            (focusable || panelRef.current)?.focus?.();
        }, 0);
        return () => {
            document.removeEventListener("keydown", onKeyDown);
            document.body.style.overflow = "";
            prevActive?.focus?.();
        };
    }, [open, onClose]);

    if (!open) return null;

    return (
        <div
            className="modal-backdrop"
            role="presentation"
            onMouseDown={(e) => {
                if (e.target === e.currentTarget) onClose?.();
            }}
        >
            <div
                ref={panelRef}
                className={`modal-panel ${size === "lg" ? "modal-lg" : ""}`.trim()}
                role="dialog"
                aria-modal="true"
                aria-labelledby="nl2sql-modal-title"
                tabIndex={-1}
            >
                <div className="modal-header">
                    <h2 id="nl2sql-modal-title" className="modal-title">{title}</h2>
                    <button
                        type="button"
                        className="btn btn-ghost btn-icon"
                        onClick={onClose}
                        aria-label="Close dialog"
                    >
                        <IconClose size={18} />
                    </button>
                </div>
                <div className="modal-body">{children}</div>
                {footer && <div className="modal-footer">{footer}</div>}
            </div>
        </div>
    );
}
