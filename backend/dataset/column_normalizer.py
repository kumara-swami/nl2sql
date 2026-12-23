from __future__ import annotations

import re
from typing import Any


SQLITE_RESERVED_KEYWORDS = frozenset({
    "ABORT", "ACTION", "ADD", "AFTER", "ALL", "ALTER", "ALWAYS", "ANALYZE",
    "AND", "AS", "ASC", "ATTACH", "AUTOINCREMENT", "BEFORE", "BEGIN", "BETWEEN",
    "BY", "CASCADE", "CASE", "CAST", "CHECK", "COLLATE", "COLUMN", "COMMIT",
    "CONFLICT", "CONSTRAINT", "CREATE", "CROSS", "CURRENT", "CURRENT_DATE",
    "CURRENT_TIME", "CURRENT_TIMESTAMP", "DATABASE", "DEFAULT", "DEFERRABLE",
    "DEFERRED", "DELETE", "DESC", "DETACH", "DISTINCT", "DO", "DROP", "EACH",
    "ELSE", "END", "ESCAPE", "EXCEPT", "EXCLUDE", "EXCLUSIVE", "EXISTS",
    "EXPLAIN", "FAIL", "FILTER", "FIRST", "FOLLOWING", "FOR", "FOREIGN",
    "FROM", "FULL", "GENERATED", "GLOB", "GROUP", "GROUPS", "HAVING", "IF",
    "IGNORE", "IMMEDIATE", "IN", "INDEX", "INDEXED", "INITIALLY", "INNER",
    "INSERT", "INSTEAD", "INTERSECT", "INTO", "IS", "ISNULL", "JOIN", "KEY",
    "LAST", "LEFT", "LIKE", "LIMIT", "MATCH", "MATERIALIZED", "NATURAL", "NO",
    "NOT", "NOTHING", "NOTNULL", "NULL", "NULLS", "OF", "OFFSET", "ON", "OR",
    "ORDER", "OTHERS", "OUTER", "OVER", "PARTITION", "PLAN", "PRAGMA",
    "PRECEDING", "PRIMARY", "QUERY", "RAISE", "RANGE", "RECURSIVE",
    "REFERENCES", "REGEXP", "REINDEX", "RELEASE", "RENAME", "REPLACE",
    "RESTRICT", "RETURNING", "RIGHT", "ROLLBACK", "ROW", "ROWS", "SAVEPOINT",
    "SELECT", "SET", "TABLE", "TEMP", "TEMPORARY", "THEN", "TIES", "TO",
    "TRANSACTION", "TRIGGER", "UNBOUNDED", "UNION", "UNIQUE", "UPDATE",
    "USING", "VACUUM", "VALUES", "VIEW", "VIRTUAL", "WHEN", "WHERE",
    "WINDOW", "WITH", "WITHOUT",
})


def _to_slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", text.strip().casefold()).strip("_")
    if slug and slug[0].isdigit():
        slug = f"col_{slug}"
    return slug


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def normalize_columns(raw_headers: list[Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """
    Convert arbitrary raw column headers into deterministic, unique,
    SQLite-safe column identifiers while preserving original names in metadata.

    - Blank headers become ``column_<idx+1>``.
    - Exact or case-insensitive duplicate headers become deterministic
      snake_case identifiers with ``_2``, ``_3`` suffixes.
    - SQLite reserved keywords become ``<slug>_col``.
    - Unique, non-empty, safe identifiers retain their physical spelling so
      existing schemas (such as trailing spaces or dots) stay compatible.
    """
    originals = ["" if h is None else str(h) for h in raw_headers]

    # Count case-insensitive occurrences of non-empty headers.
    counts: dict[str, int] = {}
    for orig in originals:
        key = orig.strip().casefold()
        if key:
            counts[key] = counts.get(key, 0) + 1

    used_casefold: set[str] = set()
    sql_names: list[str] = []
    mappings: list[dict[str, Any]] = []

    for idx, orig in enumerate(originals):
        stripped = orig.strip()
        key = stripped.casefold()
        rename_reason: str | None = None

        if not stripped:
            base = f"column_{idx + 1}"
            rename_reason = "empty_header"
        elif _has_control_chars(orig):
            base = _to_slug(orig) or f"column_{idx + 1}"
            rename_reason = "unsafe_characters"
        elif counts.get(key, 0) > 1:
            base = _to_slug(orig) or f"column_{idx + 1}"
            if base.upper() in SQLITE_RESERVED_KEYWORDS:
                base = f"{base}_col"
            rename_reason = "duplicate_header"
        elif stripped.upper() in SQLITE_RESERVED_KEYWORDS:
            base = f"{_to_slug(orig) or f'column_{idx + 1}'}_col"
            rename_reason = "reserved_keyword"
        else:
            base = orig

        candidate = base
        if candidate.casefold() in used_casefold:
            suffix_base = _to_slug(candidate) or f"column_{idx + 1}"
            if suffix_base.upper() in SQLITE_RESERVED_KEYWORDS:
                suffix_base = f"{suffix_base}_col"
            counter = 2
            candidate = f"{suffix_base}_{counter}"
            while candidate.casefold() in used_casefold:
                counter += 1
                candidate = f"{suffix_base}_{counter}"
            if rename_reason is None:
                rename_reason = "duplicate_header"

        used_casefold.add(candidate.casefold())
        sql_names.append(candidate)

        mappings.append({
            "index": idx,
            "original_name": orig,
            "sql_name": candidate,
            "normalized_name": _to_slug(orig) or candidate.casefold(),
            "was_renamed": candidate != orig,
            "rename_reason": rename_reason,
        })

    return sql_names, mappings
