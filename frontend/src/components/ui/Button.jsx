export default function Button({
    variant = "secondary",
    size = "md",
    type = "button",
    className = "",
    children,
    ...props
}) {
    const sizeClass = size === "md" ? "" : `btn-${size}`;
    return (
        <button
            type={type}
            className={`btn btn-${variant} ${sizeClass} ${className}`.trim()}
            {...props}
        >
            {children}
        </button>
    );
}
