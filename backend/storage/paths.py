from __future__ import annotations

import os
from pathlib import Path
import re


# Anchor default storage directories to the backend package directory so
# paths never shift when Uvicorn or scripts launch from a different CWD.
BACKEND_ROOT = Path(__file__).resolve().parents[1]

ENV_DATA_DIR = "NL_TO_SQL_DATA_DIR"
ENV_DB_DIR = "NL_TO_SQL_DB_DIR"
ENV_UPLOAD_DIR = "NL_TO_SQL_UPLOAD_DIR"

_WORKSPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_ALLOWED_DB_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})


def validate_workspace_id(workspace_id: str) -> str:
    """Validate that a workspace ID cannot inject path separators or traversal."""
    if not isinstance(workspace_id, str):
        raise ValueError("Workspace ID must be a string.")
    cleaned = workspace_id.strip()
    if not cleaned or not _WORKSPACE_ID_RE.match(cleaned):
        raise ValueError(
            "Invalid workspace ID. Use 1-64 alphanumeric characters, '-' or '_'."
        )
    return cleaned


def validate_conversation_id(conversation_id: str) -> str:
    """Validate that a conversation ID is a safe identifier."""
    if not isinstance(conversation_id, str):
        raise ValueError("Conversation ID must be a string.")
    cleaned = conversation_id.strip()
    if not cleaned or not _CONVERSATION_ID_RE.match(cleaned):
        raise ValueError(
            "Invalid conversation ID. Use 1-64 alphanumeric characters, '-' or '_'."
        )
    return cleaned


def is_path_within_directory(path: str | Path, directory: str | Path) -> bool:
    """Return True only when resolved ``path`` resides strictly within resolved ``directory``."""
    try:
        resolved_path = Path(path).resolve()
        resolved_dir = Path(directory).resolve()
        resolved_path.relative_to(resolved_dir)
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def validate_workspace_database_path(
    database_path: str | Path,
    allowed_roots: list[str | Path] | None = None,
    allowed_exact_paths: list[str | Path] | None = None,
    must_exist: bool = False,
) -> Path:
    """Verify database path format, lack of parent traversal, suffix, and root containment."""
    raw = str(database_path or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("Database path is empty or invalid.")
    raw_parts = Path(raw).parts
    if ".." in raw_parts:
        raise ValueError("Database path must not contain parent-directory traversal ('..').")

    resolved = Path(raw).resolve()
    if resolved.suffix.lower() not in _ALLOWED_DB_SUFFIXES:
        raise ValueError(f"Unsupported SQLite database filename extension: '{resolved.suffix}'.")

    if must_exist and (not resolved.exists() or not resolved.is_file()):
        raise ValueError("Workspace database file does not exist.")

    roots = [Path(r).resolve() for r in (allowed_roots or [get_database_directory()])]
    exact = [Path(p).resolve() for p in (allowed_exact_paths or [get_default_database_path()])]

    if resolved in exact or any(is_path_within_directory(resolved, root) for root in roots):
        return resolved

    raise ValueError("Database path resides outside configured workspace storage boundaries.")


def get_data_root() -> Path:
    """Return the configured staging/data root, or ``backend/`` by default."""
    raw = os.getenv(ENV_DATA_DIR, "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return BACKEND_ROOT


def get_database_directory() -> Path:
    """Return the absolute SQLite database and registry directory."""
    raw_db = os.getenv(ENV_DB_DIR, "").strip()
    if raw_db:
        return Path(raw_db).expanduser().resolve()
    return (get_data_root() / "databases").resolve()


def get_default_database_path() -> Path:
    """Return the absolute default/legacy SQLite database file path."""
    return (get_database_directory() / "nl_to_sql.db").resolve()


def get_upload_directory() -> Path:
    """Return the absolute uploaded datasets storage directory."""
    raw_upload = os.getenv(ENV_UPLOAD_DIR, "").strip()
    if raw_upload:
        return Path(raw_upload).expanduser().resolve()
    return (get_data_root() / "uploaded_datasets").resolve()
