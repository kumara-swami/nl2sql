export function formatBytes(bytes) {
    if (bytes === null || bytes === undefined || Number.isNaN(Number(bytes))) {
        return "—";
    }
    const n = Number(bytes);
    if (n === 0) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), units.length - 1);
    const val = n / Math.pow(1024, i);
    return `${val >= 10 || i === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[i]}`;
}

export function formatNumber(value) {
    if (value === null || value === undefined || value === "") return "—";
    const n = Number(value);
    if (!Number.isFinite(n)) return String(value);
    return n.toLocaleString(undefined, { maximumFractionDigits: 4 });
}

export function formatPercent(ratio) {
    if (ratio === null || ratio === undefined || !Number.isFinite(Number(ratio))) {
        return "—";
    }
    return `${Math.round(Number(ratio) * 100)}%`;
}

export function formatDateTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString(undefined, {
        year: "numeric",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
    });
}

export function formatCellValue(value) {
    if (value === null || value === undefined) return { text: "NULL", isNull: true, isNumber: false };
    if (typeof value === "boolean") return { text: value ? "true" : "false", isNull: false, isNumber: false };
    if (typeof value === "number") {
        return {
            text: Number.isInteger(value) ? value.toLocaleString() : value.toLocaleString(undefined, { maximumFractionDigits: 6 }),
            isNull: false,
            isNumber: true,
        };
    }
    if (typeof value === "object") {
        try {
            return { text: JSON.stringify(value), isNull: false, isNumber: false };
        } catch {
            return { text: String(value), isNull: false, isNumber: false };
        }
    }
    return { text: String(value), isNull: false, isNumber: false };
}

export function getFileExtension(filename) {
    const name = String(filename || "").trim();
    const idx = name.lastIndexOf(".");
    return idx >= 0 ? name.slice(idx).toLowerCase() : "";
}

export function csvEscapeCell(value) {
    if (value === null || value === undefined) return "";
    const str = String(value);
    if (/[",\n\r]/.test(str)) {
        return `"${str.replace(/"/g, '""')}"`;
    }
    return str;
}

export function downloadCsv(columns, rows, filename = "query-results.csv") {
    const header = columns.map(csvEscapeCell).join(",");
    const body = rows.map((row) => columns.map((col) => csvEscapeCell(row[col])).join(","));
    const blob = new Blob([[header, ...body].join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
}

const SQL_KEYWORDS = new Set([
    "SELECT", "FROM", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "LIMIT", "OFFSET",
    "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS", "ON", "AS", "AND",
    "OR", "NOT", "IN", "IS", "NULL", "LIKE", "BETWEEN", "CASE", "WHEN", "THEN", "ELSE",
    "END", "DISTINCT", "UNION", "ALL", "WITH", "RECURSIVE", "ASC", "DESC", "EXISTS",
    "CAST", "TRUE", "FALSE", "OVER", "PARTITION", "INTERSECT", "EXCEPT",
]);

const SQL_FUNCTIONS = new Set([
    "COUNT", "SUM", "AVG", "MIN", "MAX", "ROUND", "COALESCE", "IFNULL", "LOWER", "UPPER",
    "LENGTH", "SUBSTR", "SUBSTRING", "TRIM", "DATE", "STRFTIME", "JULIANDAY", "ABS",
    "ROW_NUMBER", "RANK", "DENSE_RANK", "GROUP_CONCAT",
]);

const SQL_TOKEN_RE = /(--[^\n]*|\/\*[\s\S]*?\*\/|'(?:''|[^'])*'|"(?:""|[^"])*"|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b|[(),;.*=<>!+\-/]+|\s+|.)/g;

/**
 * Pure React token splitter for safe SQL syntax highlighting (no dangerouslySetInnerHTML).
 */
export function tokenizeSql(sql) {
    if (!sql || typeof sql !== "string") return [];
    const tokens = [];
    let match;
    SQL_TOKEN_RE.lastIndex = 0;
    while ((match = SQL_TOKEN_RE.exec(sql)) !== null) {
        const text = match[0];
        let kind = "plain";
        if (text.startsWith("--") || text.startsWith("/*")) {
            kind = "comment";
        } else if (text.startsWith("'")) {
            kind = "string";
        } else if (text.startsWith('"')) {
            kind = "identifier";
        } else if (/^\d/.test(text)) {
            kind = "number";
        } else if (/^[A-Za-z_]/.test(text)) {
            const upper = text.toUpperCase();
            if (SQL_KEYWORDS.has(upper)) {
                kind = "keyword";
            } else if (SQL_FUNCTIONS.has(upper)) {
                kind = "function";
            }
        } else if (/^[=<>!+\-*/]+$/.test(text)) {
            kind = "operator";
        }
        tokens.push({ text, kind });
    }
    return tokens;
}

export function getLanguageLabel(code) {
    if (!code) return "Auto";
    const key = String(code).toLowerCase();
    const map = {
        en: "English",
        te: "Telugu (తెలుగు)",
        mixed: "Mixed EN–TE",
        transliterated_te: "Transliterated TE",
        unknown: "Unknown",
    };
    return map[key] || code;
}

export function truncateText(text, max = 90) {
    const str = String(text || "");
    return str.length > max ? `${str.slice(0, max - 1)}…` : str;
}
