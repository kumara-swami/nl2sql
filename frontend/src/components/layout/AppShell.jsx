import { useEffect, useState } from "react";
import { useApp } from "../../context/AppContext";
import { useAuth } from "../../context/AuthContext";
import { NAV_ITEMS, RESPONSE_LANGUAGE_OPTIONS } from "../../utils/constants";
import {
    IconAssistant,
    IconClose,
    IconDashboard,
    IconDataset,
    IconGlobe,
    IconHistory,
    IconLogo,
    IconMenu,
    IconSchema,
    IconSettings,
    IconWorkspace,
} from "../Icons";
import ToastContainer from "../ui/ToastContainer";

const NAV_ICONS = {
    dashboard: IconDashboard,
    workspaces: IconWorkspace,
    datasets: IconDataset,
    schema: IconSchema,
    assistant: IconAssistant,
    history: IconHistory,
    settings: IconSettings,
};

export default function AppShell({ currentRoute, onNavigate, children }) {
    const { user, isAdmin, logout } = useAuth();
    const {
        workspaces,
        activeWorkspace,
        activeWorkspaceId,
        switchWorkspace,
        preferredLanguage,
        setPreferredLanguage,
        health,
        healthStatus,
        datasets,
        relationshipsData,
        toasts,
        dismissToast,
    } = useApp();

    const [drawerOpen, setDrawerOpen] = useState(false);

    useEffect(() => {
        if (!drawerOpen) return;
        const onKeyDown = (e) => {
            if (e.key === "Escape") setDrawerOpen(false);
        };
        document.addEventListener("keydown", onKeyDown);
        return () => document.removeEventListener("keydown", onKeyDown);
    }, [drawerOpen]);

    const suggestedRelCount = (relationshipsData?.suggested || []).length;
    const staleRelCount = (relationshipsData?.stale || []).length;
    const attentionRelCount = suggestedRelCount + staleRelCount;

    const statusLabel =
        healthStatus === "online"
            ? `API & ${health?.ollama?.model || "LLM"} Ready`
            : healthStatus === "degraded"
                ? "API Online · LLM Offline"
                : healthStatus === "offline"
                    ? "Backend Offline"
                    : "Checking status…";

    const handleNavClick = (path) => {
        onNavigate(path);
        setDrawerOpen(false);
    };

    return (
        <div className="app-shell">
            <a className="skip-link" href="#main-content">
                Skip to main content
            </a>

            <div
                className={`drawer-backdrop ${drawerOpen ? "open" : ""}`}
                onClick={() => setDrawerOpen(false)}
                aria-hidden="true"
            />

            <aside
                className={`sidebar ${drawerOpen ? "open" : ""}`}
                aria-label="Primary navigation"
            >
                <div className="sidebar-brand">
                    <a
                        href="#/"
                        className="flex-row"
                        style={{ gap: 12, textDecoration: "none", minWidth: 0, flex: 1 }}
                        onClick={(e) => {
                            e.preventDefault();
                            handleNavClick("#/");
                        }}
                    >
                        <span className="sidebar-logo">
                            <IconLogo size={18} />
                        </span>
                        <span className="sidebar-brand-text">
                            <span className="sidebar-brand-name">NL2SQL Studio</span>
                            <span className="sidebar-brand-sub">Multilingual SQL Analytics</span>
                        </span>
                    </a>
                    <button
                        type="button"
                        className="drawer-close-btn"
                        onClick={() => setDrawerOpen(false)}
                        aria-label="Close navigation menu"
                    >
                        <IconClose size={18} />
                    </button>
                </div>

                <nav className="sidebar-nav">
                    <div className="sidebar-section-label">Workspace</div>
                    {NAV_ITEMS.slice(0, 4).map((item) => {
                        const Icon = NAV_ICONS[item.id];
                        const isActive =
                            currentRoute === item.id ||
                            (item.id === "datasets" && currentRoute === "dataset-detail");
                        let badge = null;
                        if (item.id === "datasets" && datasets.length > 0) badge = datasets.length;
                        if (item.id === "schema" && attentionRelCount > 0) badge = attentionRelCount;
                        return (
                            <button
                                key={item.id}
                                type="button"
                                className={`nav-link ${isActive ? "active" : ""}`}
                                aria-current={isActive ? "page" : undefined}
                                onClick={() => handleNavClick(item.path)}
                            >
                                <Icon size={18} />
                                <span>{item.label}</span>
                                {badge !== null && (
                                    <span className="nav-badge" title={`${badge} items`}>
                                        {badge}
                                    </span>
                                )}
                            </button>
                        );
                    })}

                    <div className="sidebar-section-label" style={{ marginTop: 12 }}>
                        Query & System
                    </div>
                    {NAV_ITEMS.slice(4).map((item) => {
                        const Icon = NAV_ICONS[item.id];
                        const isActive = currentRoute === item.id;
                        return (
                            <button
                                key={item.id}
                                type="button"
                                className={`nav-link ${isActive ? "active" : ""}`}
                                aria-current={isActive ? "page" : undefined}
                                onClick={() => handleNavClick(item.path)}
                            >
                                <Icon size={18} />
                                <span>{item.label}</span>
                            </button>
                        );
                    })}
                    {isAdmin && (
                        <button
                            type="button"
                            className={`nav-link ${currentRoute === "admin" ? "active" : ""}`}
                            aria-current={currentRoute === "admin" ? "page" : undefined}
                            onClick={() => handleNavClick("#/admin")}
                        >
                            <IconSettings size={18} />
                            <span>Admin</span>
                        </button>
                    )}
                </nav>

                <div className="sidebar-footer">
                    <div className="sidebar-footer-card">
                        <div className="sidebar-footer-row">
                            <span>Signed in</span>
                            <span style={{ color: "#e2e8f0", fontWeight: 600 }}>
                                {user?.global_role === "admin" ? "Admin" : "Member"}
                            </span>
                        </div>
                        <div className="sidebar-footer-row">
                            <span className="truncate" style={{ color: "#e2e8f0", maxWidth: 185 }}>
                                {user?.display_name || user?.email || "User"}
                            </span>
                        </div>
                        <div className="sidebar-footer-row">
                            <span>Workspace</span>
                            <span className="truncate" style={{ color: "#e2e8f0", maxWidth: 118 }}>
                                {activeWorkspace?.name || activeWorkspaceId || "None"}
                            </span>
                        </div>
                        <button
                            type="button"
                            className="nav-link"
                            style={{ marginTop: 8, padding: "6px 10px", justifyContent: "center", background: "rgba(255,255,255,0.08)" }}
                            onClick={() => {
                                setDrawerOpen(false);
                                logout();
                            }}
                        >
                            Sign Out
                        </button>
                    </div>
                </div>
            </aside>

            <div className="app-main">
                <header className="topbar">
                    <div className="topbar-left">
                        <button
                            type="button"
                            className="mobile-menu-btn"
                            onClick={() => setDrawerOpen(true)}
                            aria-label="Open navigation menu"
                            aria-expanded={drawerOpen}
                        >
                            <IconMenu size={20} />
                        </button>

                        <label className="topbar-control">
                            <IconWorkspace size={16} />
                            <span className="topbar-label-text font-medium">Workspace</span>
                            <select
                                className="topbar-select"
                                aria-label="Active workspace"
                                value={activeWorkspaceId || ""}
                                onChange={(e) => {
                                    if (e.target.value) switchWorkspace(e.target.value);
                                }}
                                disabled={workspaces.length === 0}
                            >
                                {workspaces.length === 0 ? (
                                    <option value="">No workspaces</option>
                                ) : (
                                    workspaces.map((ws) => (
                                        <option key={ws.workspace_id} value={ws.workspace_id}>
                                            {ws.name}
                                        </option>
                                    ))
                                )}
                            </select>
                        </label>
                    </div>

                    <div className="topbar-right">
                        <label className="topbar-control">
                            <IconGlobe size={16} />
                            <span className="topbar-label-text font-medium">Language</span>
                            <select
                                className="topbar-select"
                                aria-label="Preferred response language"
                                value={preferredLanguage}
                                onChange={(e) => setPreferredLanguage(e.target.value)}
                            >
                                {RESPONSE_LANGUAGE_OPTIONS.map((opt) => (
                                    <option key={opt.value || "auto"} value={opt.value}>
                                        {opt.label}
                                    </option>
                                ))}
                            </select>
                        </label>

                        <button
                            type="button"
                            className="status-pill"
                            onClick={() => onNavigate("#/settings")}
                            title={
                                healthStatus === "degraded"
                                    ? `Ollama status: ${health?.ollama?.error || "unavailable"}`
                                    : statusLabel
                            }
                        >
                            <span className={`status-dot ${healthStatus}`} aria-hidden="true" />
                            <span className="status-pill-text">{statusLabel}</span>
                        </button>
                    </div>
                </header>

                <main
                    id="main-content"
                    className={`page-content ${currentRoute === "assistant" ? "assistant-content" : ""}`.trim()}
                    tabIndex={-1}
                >
                    {children}
                </main>
            </div>

            <ToastContainer toasts={toasts} onDismiss={dismissToast} />
        </div>
    );
}
