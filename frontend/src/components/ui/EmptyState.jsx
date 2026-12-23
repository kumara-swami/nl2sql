export default function EmptyState({ icon, title, description, action }) {
    return (
        <div className="empty-state">
            {icon && <div className="empty-state-icon">{icon}</div>}
            {title && <h3 className="empty-state-title">{title}</h3>}
            {description && <p className="empty-state-desc">{description}</p>}
            {action && <div>{action}</div>}
        </div>
    );
}
