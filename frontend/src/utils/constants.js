// Backend-verified dataset limits from backend/dataset/config.py
export const DATASET_LIMITS = Object.freeze({
    allowedExtensions: [".csv", ".xlsx", ".xls"],
    maxUploadBytes: 25 * 1024 * 1024, // 25 MB
    maxUploadMB: 25,
    maxRows: 100_000,
    maxColumns: 200,
    maxSheets: 20,
    maxSampleValues: 20,
    csvEncodings: ["utf-8-sig", "utf-8", "cp1252", "latin-1"],
    csvDelimiters: [",", ";", "\\t", "|"],
});

// Backend-verified execution limits from backend/sql/execution_config.py
export const EXECUTION_LIMITS = Object.freeze({
    maxExecutionTimeS: 10,
    maxSqlLength: 10_000,
    maxOutputRows: 1000,
    maxOutputColumns: 100,
    maxJoins: 8,
    maxCtes: 5,
    maxSubqueries: 6,
    maxConcurrentExecutions: 4,
});

// Language modes aligned with backend/language/localization.py
export const RESPONSE_LANGUAGE_OPTIONS = Object.freeze([
    { value: "", label: "Auto (Match Question)", short: "Auto", hint: "Follows detected query language" },
    { value: "en", label: "English", short: "EN", hint: "English explanations & summaries" },
    { value: "te", label: "తెలుగు (Telugu)", short: "TE", hint: "Telugu explanations & summaries" },
    { value: "mixed", label: "Mixed (English–Telugu)", short: "Mix", hint: "Code-switched explanations" },
]);

export const INPUT_LANGUAGE_LABELS = Object.freeze({
    en: "English",
    te: "Telugu (తెలుగు)",
    mixed: "Mixed English–Telugu",
    transliterated_te: "Transliterated Telugu",
    unknown: "Unknown",
});

export const NAV_ITEMS = Object.freeze([
    { id: "dashboard", label: "Dashboard", path: "#/", description: "Workspace overview and quick actions" },
    { id: "workspaces", label: "Workspaces", path: "#/workspaces", description: "Create, inspect, and switch isolated workspaces" },
    { id: "datasets", label: "Datasets", path: "#/datasets", description: "Upload, inspect, soft-delete, and restore datasets" },
    { id: "schema", label: "Schema Manager", path: "#/schema", description: "Tables, columns, keys, and relationship lifecycle" },
    { id: "assistant", label: "SQL Assistant", path: "#/assistant", description: "Multilingual conversational query workspace" },
    { id: "history", label: "Query History", path: "#/history", description: "Persisted conversation turns and generated SQL" },
    { id: "settings", label: "Settings", path: "#/settings", description: "System health, limits, and preferences" },
]);

export const RELATIONSHIP_STATUS_META = Object.freeze({
    declared: { label: "Declared FK", tone: "success", description: "Explicitly declared SQLite foreign key" },
    confirmed: { label: "Confirmed", tone: "info", description: "Manually confirmed for multi-table JOINs" },
    suggested: { label: "Suggested", tone: "warning", description: "Inferred candidate — requires explicit confirmation" },
    rejected: { label: "Rejected", tone: "neutral", description: "Rejected by user — excluded from JOIN planning" },
    stale: { label: "Stale", tone: "danger", description: "Schema changed since confirmation — review required" },
});
