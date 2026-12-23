import { IconGlobe, IconInfo, IconRefresh, IconSettings } from "../components/Icons";
import Badge from "../components/ui/Badge";
import Button from "../components/ui/Button";
import ErrorBanner from "../components/ui/ErrorBanner";
import PageHeader from "../components/ui/PageHeader";
import { useApp } from "../context/AppContext";
import { API_BASE_URL } from "../services/api";
import {
    DATASET_LIMITS,
    EXECUTION_LIMITS,
    RESPONSE_LANGUAGE_OPTIONS,
} from "../utils/constants";

export default function SettingsPage() {
    const {
        health,
        healthStatus,
        healthError,
        refreshHealth,
        preferredLanguage,
        setPreferredLanguage,
    } = useApp();

    return (
        <div className="stack-6">
            <PageHeader
                breadcrumbs={[{ label: "Home", href: "#/" }, { label: "Settings" }]}
                title="Settings & System Status"
                description="Inspect live backend connectivity, Ollama model status, language preferences, and enforced resource limits."
                actions={
                    <Button variant="secondary" onClick={refreshHealth}>
                        <IconRefresh size={15} /> Recheck Health
                    </Button>
                }
            />

            {healthError && <ErrorBanner error={healthError} />}

            <div className="grid-2">
                {/* System Health */}
                <section className="card stack-4">
                    <div className="flex-between">
                        <h2 className="card-title flex-row">
                            <IconSettings size={17} /> Backend & Model Status
                        </h2>
                        <Badge
                            tone={
                                healthStatus === "online"
                                    ? "success"
                                    : healthStatus === "degraded"
                                        ? "warning"
                                        : "danger"
                            }
                        >
                            {healthStatus.toUpperCase()}
                        </Badge>
                    </div>

                    <div className="stack-2 text-sm">
                        <div className="flex-between">
                            <span className="text-muted">API Base URL</span>
                            <code className="text-xs">{API_BASE_URL}</code>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Backend Active Workspace</span>
                            <code className="text-xs">{health?.workspace_id || "—"}</code>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Database Loaded</span>
                            <Badge tone={health?.database_loaded ? "success" : "neutral"}>
                                {health ? (health.database_loaded ? "Yes" : "No") : "Unknown"}
                            </Badge>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Schema Loaded</span>
                            <Badge tone={health?.schema_loaded ? "success" : "neutral"}>
                                {health ? (health.schema_loaded ? "Yes" : "No") : "Unknown"}
                            </Badge>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Ollama Connected</span>
                            <Badge tone={health?.ollama?.connected ? "success" : "warning"}>
                                {health ? (health.ollama?.connected ? "Connected" : "Offline") : "Unknown"}
                            </Badge>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Configured Model</span>
                            <code className="text-xs">{health?.ollama?.model || "qwen2.5:1.5b"}</code>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Model Available</span>
                            <Badge tone={health?.ollama?.model_available ? "success" : "warning"}>
                                {health ? (health.ollama?.model_available ? "Available" : "Unavailable") : "Unknown"}
                            </Badge>
                        </div>
                    </div>

                    {health?.ollama?.error && (
                        <ErrorBanner
                            tone="warning"
                            error={{
                                title: "Local Ollama service unreachable",
                                message: "Start Ollama with the configured model to enable live NL-to-SQL generation.",
                                technical: health.ollama.error,
                            }}
                        />
                    )}
                </section>

                {/* Language Preference */}
                <section className="card stack-4">
                    <h2 className="card-title flex-row">
                        <IconGlobe size={17} /> Language Preference
                    </h2>
                    <div className="form-field">
                        <label htmlFor="settings-lang" className="form-label">
                            Default Response Language
                        </label>
                        <select
                            id="settings-lang"
                            className="select"
                            value={preferredLanguage}
                            onChange={(e) => setPreferredLanguage(e.target.value)}
                        >
                            {RESPONSE_LANGUAGE_OPTIONS.map((opt) => (
                                <option key={opt.value || "auto"} value={opt.value}>
                                    {opt.label} — {opt.hint}
                                </option>
                            ))}
                        </select>
                        <span className="form-hint">
                            Stored locally in browser preferences. Input queries always support English, Telugu (తెలుగు), Mixed English–Telugu, and Transliterated Telugu.
                        </span>
                    </div>

                    <div className="alert alert-info text-xs">
                        <IconInfo size={15} style={{ flexShrink: 0, marginTop: 1 }} />
                        <span>
                            <strong>Identity & Security:</strong> Backend authentication (scrypt password hashing, DB-backed opaque tokens, HttpOnly refresh cookies) and workspace-aware RBAC (Admin, Owner, Member) are enabled. Access tokens remain strictly in memory and are never stored in <code>localStorage</code>.
                        </span>
                    </div>
                </section>

                {/* Dataset Upload Limits */}
                <section className="card stack-3">
                    <div>
                        <h2 className="card-title">Dataset Upload Limits</h2>
                        <p className="card-subtitle">Verified from <code>backend/dataset/config.py</code></p>
                    </div>
                    <div className="stack-2 text-sm">
                        <div className="flex-between">
                            <span className="text-muted">Supported formats</span>
                            <code>{DATASET_LIMITS.allowedExtensions.join(", ")}</code>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Max file size</span>
                            <strong>{DATASET_LIMITS.maxUploadMB} MB</strong>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Max rows</span>
                            <strong>{DATASET_LIMITS.maxRows.toLocaleString()}</strong>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Max columns</span>
                            <strong>{DATASET_LIMITS.maxColumns}</strong>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Max Excel sheets</span>
                            <strong>{DATASET_LIMITS.maxSheets}</strong>
                        </div>
                    </div>
                </section>

                {/* Execution Limits */}
                <section className="card stack-3">
                    <div>
                        <h2 className="card-title">SQL Execution Limits</h2>
                        <p className="card-subtitle">Verified from <code>backend/sql/execution_config.py</code></p>
                    </div>
                    <div className="stack-2 text-sm">
                        <div className="flex-between">
                            <span className="text-muted">Execution timeout</span>
                            <strong>{EXECUTION_LIMITS.maxExecutionTimeS} s</strong>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Max output rows</span>
                            <strong>{EXECUTION_LIMITS.maxOutputRows.toLocaleString()}</strong>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Max output columns</span>
                            <strong>{EXECUTION_LIMITS.maxOutputColumns}</strong>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Max JOINs / CTEs / Subqueries</span>
                            <strong>
                                {EXECUTION_LIMITS.maxJoins} / {EXECUTION_LIMITS.maxCtes} / {EXECUTION_LIMITS.maxSubqueries}
                            </strong>
                        </div>
                        <div className="flex-between">
                            <span className="text-muted">Max concurrent executions</span>
                            <strong>{EXECUTION_LIMITS.maxConcurrentExecutions}</strong>
                        </div>
                    </div>
                </section>
            </div>
        </div>
    );
}
