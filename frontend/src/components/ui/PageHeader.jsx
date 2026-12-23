import { IconChevronRight } from "../Icons";

export default function PageHeader({ breadcrumbs = [], title, description, actions }) {
    return (
        <header className="page-header">
            <div style={{ minWidth: 0 }}>
                {breadcrumbs.length > 0 && (
                    <nav className="breadcrumbs" aria-label="Breadcrumb">
                        {breadcrumbs.map((crumb, idx) => (
                            <span key={`${crumb.label}-${idx}`} className="flex-row" style={{ gap: 6 }}>
                                {idx > 0 && <IconChevronRight size={13} />}
                                {crumb.href ? (
                                    <a href={crumb.href}>{crumb.label}</a>
                                ) : (
                                    <span aria-current={idx === breadcrumbs.length - 1 ? "page" : undefined}>
                                        {crumb.label}
                                    </span>
                                )}
                            </span>
                        ))}
                    </nav>
                )}
                <h1 className="page-title">{title}</h1>
                {description && <p className="page-description">{description}</p>}
            </div>
            {actions && <div className="page-actions">{actions}</div>}
        </header>
    );
}
