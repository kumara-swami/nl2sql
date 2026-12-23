import { IconSpinner } from "../Icons";

export default function LoadingState({ label = "Loading...", rows = 0 }) {
    if (rows > 0) {
        return (
            <div className="stack-3" role="status" aria-live="polite">
                <span className="sr-only">{label}</span>
                {Array.from({ length: rows }).map((_, i) => (
                    <div
                        key={i}
                        className="skeleton"
                        style={{ height: 22, width: i % 2 === 0 ? "100%" : "82%" }}
                    />
                ))}
            </div>
        );
    }

    return (
        <div className="loading-box" role="status" aria-live="polite">
            <IconSpinner size={18} />
            <span>{label}</span>
        </div>
    );
}
