import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import AppShell from "./components/layout/AppShell";
import LoadingState from "./components/ui/LoadingState";
import { AppProvider, useApp } from "./context/AppContext";
import { AuthProvider, useAuth } from "./context/AuthContext";
import AuthPage from "./pages/AuthPage";
import DashboardPage from "./pages/DashboardPage";

const WorkspacesPage = lazy(() => import("./pages/WorkspacesPage"));
const DatasetsPage = lazy(() => import("./pages/DatasetsPage"));
const DatasetDetailPage = lazy(() => import("./pages/DatasetDetailPage"));
const SchemaManagerPage = lazy(() => import("./pages/SchemaManagerPage"));
const SQLAssistantPage = lazy(() => import("./pages/SQLAssistantPage"));
const QueryHistoryPage = lazy(() => import("./pages/QueryHistoryPage"));
const SettingsPage = lazy(() => import("./pages/SettingsPage"));
const AdminPage = lazy(() => import("./pages/AdminPage"));

function parseHashRoute(rawHash) {
    const cleaned = (rawHash || "#/").replace(/^#/, "") || "/";
    const [pathPart, queryPart] = cleaned.split("?");
    const path = pathPart.startsWith("/") ? pathPart : `/${pathPart}`;
    const queryParams = {};
    if (queryPart) {
        new URLSearchParams(queryPart).forEach((value, key) => {
            queryParams[key] = value;
        });
    }

    if (path === "/" || path === "/dashboard") {
        return { route: "dashboard", datasetId: null, queryParams };
    }
    if (path === "/workspaces") {
        return { route: "workspaces", datasetId: null, queryParams };
    }
    if (path === "/datasets") {
        return { route: "datasets", datasetId: null, queryParams };
    }
    if (path.startsWith("/datasets/")) {
        const dsId = decodeURIComponent(path.slice("/datasets/".length));
        return { route: "dataset-detail", datasetId: dsId, queryParams };
    }
    if (path === "/schema") {
        return { route: "schema", datasetId: null, queryParams };
    }
    if (path === "/assistant") {
        return { route: "assistant", datasetId: null, queryParams };
    }
    if (path === "/history") {
        return { route: "history", datasetId: null, queryParams };
    }
    if (path === "/settings") {
        return { route: "settings", datasetId: null, queryParams };
    }
    if (path === "/admin") {
        return { route: "admin", datasetId: null, queryParams };
    }
    return { route: "dashboard", datasetId: null, queryParams };
}

function RoutedPages({ route, datasetId, queryParams, onNavigate }) {
    const { activeWorkspaceId } = useApp();
    switch (route) {
        case "workspaces":
            return <WorkspacesPage onNavigate={onNavigate} />;
        case "datasets":
            return <DatasetsPage onNavigate={onNavigate} />;
        case "dataset-detail":
            return <DatasetDetailPage key={`${activeWorkspaceId}-${datasetId}`} datasetId={datasetId} onNavigate={onNavigate} />;
        case "schema":
            return <SchemaManagerPage onNavigate={onNavigate} />;
        case "assistant":
            return (
                <SQLAssistantPage
                    key={`${activeWorkspaceId || "none"}-${queryParams.dataset || ""}`}
                    queryParams={queryParams}
                    onNavigate={onNavigate}
                />
            );
        case "history":
            return <QueryHistoryPage onNavigate={onNavigate} />;
        case "settings":
            return <SettingsPage onNavigate={onNavigate} />;
        case "admin":
            return <AdminPage onNavigate={onNavigate} />;
        case "dashboard":
        default:
            return <DashboardPage onNavigate={onNavigate} />;
    }
}

function AuthenticatedShell({ route, datasetId, queryParams, onNavigate }) {
    const { user, isAuthenticated, authLoading } = useAuth();

    if (authLoading) {
        return (
            <div style={{ minHeight: "100vh", display: "flex", alignItems: "center", justifyContent: "center", padding: 24 }}>
                <div className="card" style={{ width: "100%", maxWidth: 420 }}>
                    <LoadingState label="Checking session…" rows={3} />
                </div>
            </div>
        );
    }

    if (!isAuthenticated) {
        return <AuthPage />;
    }

    return (
        <AppProvider key={user.user_id}>
            <AppShell currentRoute={route} onNavigate={onNavigate}>
                <Suspense fallback={<div className="card"><LoadingState label="Loading view…" rows={4} /></div>}>
                    <RoutedPages
                        route={route}
                        datasetId={datasetId}
                        queryParams={queryParams}
                        onNavigate={onNavigate}
                    />
                </Suspense>
            </AppShell>
        </AppProvider>
    );
}

function App() {
    const [hash, setHash] = useState(() => window.location.hash || "#/");

    useEffect(() => {
        const onHashChange = () => setHash(window.location.hash || "#/");
        window.addEventListener("hashchange", onHashChange);
        return () => window.removeEventListener("hashchange", onHashChange);
    }, []);

    const navigate = useCallback((path) => {
        const target = path.startsWith("#") ? path : `#${path}`;
        if (window.location.hash === target) {
            setHash(target);
        } else {
            window.location.hash = target;
        }
    }, []);

    const { route, datasetId, queryParams } = parseHashRoute(hash);

    return (
        <AuthProvider>
            <AuthenticatedShell
                route={route}
                datasetId={datasetId}
                queryParams={queryParams}
                onNavigate={navigate}
            />
        </AuthProvider>
    );
}

export default App;
