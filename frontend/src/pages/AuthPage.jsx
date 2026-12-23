import { useState } from "react";
import { IconLogo } from "../components/Icons";
import Button from "../components/ui/Button";
import ErrorBanner from "../components/ui/ErrorBanner";
import { useAuth } from "../context/AuthContext";
import { API_CONFIG_MISSING, normalizeApiError } from "../services/api";

export default function AuthPage() {
    const { login, register, authNotice, clearNotice } = useAuth();
    const [mode, setMode] = useState("login");
    const [email, setEmail] = useState("");
    const [password, setPassword] = useState("");
    const [displayName, setDisplayName] = useState("");
    const [submitting, setSubmitting] = useState(false);
    const [error, setError] = useState(null);

    const handleSubmit = async (e) => {
        e.preventDefault();
        setError(null);
        clearNotice();
        setSubmitting(true);
        try {
            if (mode === "login") {
                await login(email.trim(), password);
            } else {
                await register({
                    email: email.trim(),
                    password,
                    displayName: displayName.trim() || undefined,
                });
            }
            setPassword("");
        } catch (err) {
            setError(
                normalizeApiError(
                    err,
                    mode === "login" ? "Sign in failed." : "Account registration failed."
                )
            );
        } finally {
            setSubmitting(false);
        }
    };

    const switchMode = (nextMode) => {
        setMode(nextMode);
        setError(null);
        clearNotice();
    };

    return (
        <div
            style={{
                minHeight: "100vh",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                padding: 20,
                background: "var(--bg-canvas)",
            }}
        >
            <div className="card" style={{ width: "100%", maxWidth: 440, padding: 28 }}>
                <div className="flex-row" style={{ gap: 12, marginBottom: 20 }}>
                    <span className="sidebar-logo">
                        <IconLogo size={20} />
                    </span>
                    <div>
                        <h1 style={{ fontSize: "1.25rem", margin: 0 }}>NL2SQL Studio</h1>
                        <p className="text-muted" style={{ fontSize: "0.8125rem", margin: 0 }}>
                            Multilingual &amp; Conversational SQL Analytics
                        </p>
                    </div>
                </div>

                {API_CONFIG_MISSING && (
                    <div style={{ marginBottom: 16 }}>
                        <ErrorBanner
                            tone="warning"
                            title="API URL Not Configured"
                            message="Set VITE_API_BASE_URL when building the frontend for production."
                        />
                    </div>
                )}

                {authNotice && (
                    <div style={{ marginBottom: 16 }}>
                        <ErrorBanner tone="warning" title="Session Notice" message={authNotice} />
                    </div>
                )}

                {error && (
                    <div style={{ marginBottom: 16 }}>
                        <ErrorBanner error={error} onDismiss={() => setError(null)} />
                    </div>
                )}

                <div
                    role="tablist"
                    aria-label="Authentication mode"
                    style={{
                        display: "grid",
                        gridTemplateColumns: "1fr 1fr",
                        gap: 8,
                        marginBottom: 20,
                    }}
                >
                    <Button
                        type="button"
                        role="tab"
                        aria-selected={mode === "login"}
                        variant={mode === "login" ? "primary" : "secondary"}
                        onClick={() => switchMode("login")}
                    >
                        Sign In
                    </Button>
                    <Button
                        type="button"
                        role="tab"
                        aria-selected={mode === "register"}
                        variant={mode === "register" ? "primary" : "secondary"}
                        onClick={() => switchMode("register")}
                    >
                        Create Account
                    </Button>
                </div>

                <form onSubmit={handleSubmit} className="stack-md">
                    {mode === "register" && (
                        <div className="field">
                            <label htmlFor="auth-display-name" className="field-label">
                                Display Name
                            </label>
                            <input
                                id="auth-display-name"
                                className="input"
                                type="text"
                                autoComplete="name"
                                value={displayName}
                                onChange={(e) => setDisplayName(e.target.value)}
                                placeholder="e.g. Ananya Rao"
                                maxLength={128}
                            />
                        </div>
                    )}

                    <div className="field">
                        <label htmlFor="auth-email" className="field-label">
                            Email Address
                        </label>
                        <input
                            id="auth-email"
                            className="input"
                            type="email"
                            required
                            autoComplete="email"
                            value={email}
                            onChange={(e) => setEmail(e.target.value)}
                            placeholder="you@example.com"
                        />
                    </div>

                    <div className="field">
                        <label htmlFor="auth-password" className="field-label">
                            Password
                        </label>
                        <input
                            id="auth-password"
                            className="input"
                            type="password"
                            required
                            autoComplete={mode === "login" ? "current-password" : "new-password"}
                            value={password}
                            onChange={(e) => setPassword(e.target.value)}
                            placeholder={mode === "login" ? "Enter password" : "Min. 10 chars, upper/lower/digit/symbol"}
                            minLength={mode === "register" ? 10 : 1}
                        />
                        {mode === "register" && (
                            <p className="field-hint">
                                Requires at least 10 characters with uppercase, lowercase, digit, and special character.
                            </p>
                        )}
                    </div>

                    <Button type="submit" variant="primary" disabled={submitting} style={{ width: "100%" }}>
                        {submitting
                            ? (mode === "login" ? "Signing in…" : "Creating account…")
                            : (mode === "login" ? "Sign In" : "Create Account")}
                    </Button>
                </form>

                <p className="text-muted" style={{ fontSize: "0.75rem", marginTop: 18, marginBottom: 0 }}>
                    Access tokens are kept in memory only. Sessions are backed by HttpOnly refresh cookies and server-side revocation.
                </p>
            </div>
        </div>
    );
}
