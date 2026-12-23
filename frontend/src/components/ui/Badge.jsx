export default function Badge({ tone = "neutral", children, title, className = "" }) {
    return (
        <span className={`badge badge-${tone} ${className}`.trim()} title={title}>
            {children}
        </span>
    );
}
