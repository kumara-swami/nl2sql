import { useCallback, useEffect, useState } from "react";
import Badge from "../components/ui/Badge";
import Button from "../components/ui/Button";
import ErrorBanner from "../components/ui/ErrorBanner";
import LoadingState from "../components/ui/LoadingState";
import PageHeader from "../components/ui/PageHeader";
import { useAuth } from "../context/AuthContext";
import {
    adminListAuditEvents,
    adminListUsers,
    adminUpdateUserRole,
    adminUpdateUserStatus,
    normalizeApiError,
} from "../services/api";

export default function AdminPage() {
    const { isAdmin, user: currentUser } = useAuth();
    const [tab, setTab] = useState("users");
    const [users, setUsers] = useState([]);
    const [events, setEvents] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);

    const loadData = useCallback(async () => {
        if (!isAdmin) return;
        setLoading(true);
        setError(null);
        try {
            const [uRes, eRes] = await Promise.all([
                adminListUsers({ limit: 200 }),
                adminListAuditEvents({ limit: 150 }),
            ]);
            setUsers(uRes.users || []);
            setEvents(eRes.events || []);
        } catch (err) {
            setError(normalizeApiError(err, "Unable to load administration data."));
        } finally {
            setLoading(false);
        }
    }, [isAdmin]);

    useEffect(() => {
        if (!isAdmin) return undefined;
        let active = true;
        const load = async () => {
            try {
                const [uRes, eRes] = await Promise.all([
                    adminListUsers({ limit: 200 }),
                    adminListAuditEvents({ limit: 150 }),
                ]);
                if (!active) return;
                setUsers(uRes.users || []);
                setEvents(eRes.events || []);
                setError(null);
            } catch (err) {
                if (!active) return;
                setError(normalizeApiError(err, "Unable to load administration data."));
            } finally {
                if (active) setLoading(false);
            }
        };
        load();
        return () => {
            active = false;
        };
    }, [isAdmin]);

    if (!isAdmin) {
        return (
            <div className="card">
                <ErrorBanner
                    tone="danger"
                    title="Administrator Access Required"
                    message="Your account does not have permission to view user management or security audit logs."
                />
            </div>
        );
    }

    const handleStatusChange = async (targetUser, nextStatus) => {
        try {
            await adminUpdateUserStatus(targetUser.user_id, nextStatus);
            await loadData();
        } catch (err) {
            setError(normalizeApiError(err, "Failed to update user status."));
        }
    };

    const handleRoleChange = async (targetUser, nextRole) => {
        try {
            await adminUpdateUserRole(targetUser.user_id, nextRole);
            await loadData();
        } catch (err) {
            setError(normalizeApiError(err, "Failed to update user role."));
        }
    };

    return (
        <div className="stack-lg">
            <PageHeader
                title="Administration"
                description="Manage user accounts, global roles, lockouts, and security audit events."
                actions={(
                    <Button variant="secondary" onClick={loadData} disabled={loading}>
                        Refresh
                    </Button>
                )}
            />

            {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

            <div className="flex-row" style={{ gap: 8 }}>
                <Button variant={tab === "users" ? "primary" : "secondary"} onClick={() => setTab("users")}>
                    Users ({users.length})
                </Button>
                <Button variant={tab === "audit" ? "primary" : "secondary"} onClick={() => setTab("audit")}>
                    Audit Events ({events.length})
                </Button>
            </div>

            {loading ? (
                <div className="card"><LoadingState label="Loading admin records…" rows={5} /></div>
            ) : tab === "users" ? (
                <div className="card table-wrap">
                    <table className="data-table">
                        <thead>
                            <tr>
                                <th>Email</th>
                                <th>Name</th>
                                <th>Global Role</th>
                                <th>Status</th>
                                <th>Failed Logins</th>
                                <th>Actions</th>
                            </tr>
                        </thead>
                        <tbody>
                            {users.map((u) => {
                                const isSelf = u.user_id === currentUser?.user_id;
                                return (
                                    <tr key={u.user_id}>
                                        <td>{u.email}</td>
                                        <td>{u.display_name}</td>
                                        <td>
                                            <Badge tone={u.global_role === "admin" ? "info" : "neutral"}>
                                                {u.global_role}
                                            </Badge>
                                        </td>
                                        <td>
                                            <Badge tone={u.status === "active" ? "success" : "danger"}>
                                                {u.status}
                                            </Badge>
                                        </td>
                                        <td>{u.failed_login_attempts || 0}</td>
                                        <td>
                                            <div className="flex-row" style={{ gap: 6, flexWrap: "wrap" }}>
                                                {!isSelf && u.status === "active" && (
                                                    <Button
                                                        variant="secondary"
                                                        onClick={() => handleStatusChange(u, "disabled")}
                                                    >
                                                        Disable
                                                    </Button>
                                                )}
                                                {u.status !== "active" && (
                                                    <Button
                                                        variant="primary"
                                                        onClick={() => handleStatusChange(u, "active")}
                                                    >
                                                        Activate / Unlock
                                                    </Button>
                                                )}
                                                {!isSelf && (
                                                    <Button
                                                        variant="secondary"
                                                        onClick={() => handleRoleChange(u, u.global_role === "admin" ? "user" : "admin")}
                                                    >
                                                        Make {u.global_role === "admin" ? "User" : "Admin"}
                                                    </Button>
                                                )}
                                            </div>
                                        </td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                </div>
            ) : (
                <div className="card table-wrap">
                    <table className="data-table">
                        <thead>
                            <tr>
                                <th>Timestamp</th>
                                <th>Action</th>
                                <th>Outcome</th>
                                <th>User ID</th>
                                <th>Workspace</th>
                                <th>Client IP</th>
                            </tr>
                        </thead>
                        <tbody>
                            {events.map((ev) => (
                                <tr key={ev.event_id}>
                                    <td style={{ whiteSpace: "nowrap" }}>{ev.timestamp}</td>
                                    <td><code>{ev.action}</code></td>
                                    <td>
                                        <Badge tone={ev.outcome === "success" ? "success" : "danger"}>
                                            {ev.outcome}
                                        </Badge>
                                    </td>
                                    <td><code>{ev.user_id || "—"}</code></td>
                                    <td><code>{ev.workspace_id || "—"}</code></td>
                                    <td><code>{ev.client_ip || "—"}</code></td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}
        </div>
    );
}
