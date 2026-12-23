from __future__ import annotations

from pathlib import Path
import re
from uuid import uuid4

from fastapi import UploadFile

from .config import DatasetConfig, get_dataset_config
from .validator import DatasetValidationError, validate_file
from storage.paths import get_upload_directory, is_path_within_directory


UPLOAD_DIRECTORY = get_upload_directory()

_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_-]+")
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
})


def _sanitize_upload_stem(raw_name: str) -> str:
    stem = Path(raw_name).stem
    stem = _SAFE_STEM_RE.sub("_", stem).strip("._-")
    if not stem or stem.upper() in _WINDOWS_RESERVED_NAMES:
        stem = "dataset"
    return stem[:64]


def refresh_upload_directory() -> Path:
    """Re-evaluate upload directory from environment variables."""
    global UPLOAD_DIRECTORY
    UPLOAD_DIRECTORY = get_upload_directory()
    return UPLOAD_DIRECTORY


def cleanup_uploaded_file(file_path: Path | str | None) -> None:
    """Remove an incomplete or temporary uploaded file safely."""
    if not file_path:
        return
    path = Path(file_path)
    try:
        if path.exists() and path.is_file():
            path.unlink()
    except OSError:
        pass


def save_uploaded_file(
    upload_file: UploadFile,
    config: DatasetConfig | None = None,
) -> Path:
    """Stream upload to a unique generated path while enforcing size limits."""
    cfg = config or get_dataset_config()

    if not upload_file.filename or "\x00" in upload_file.filename:
        raise DatasetValidationError("Filename is missing or invalid.")

    raw_name = upload_file.filename.replace("\\", "/")
    if ".." in raw_name.split("/"):
        raise DatasetValidationError("Filename contains invalid path traversal sequence.")

    safe_filename = Path(raw_name).name
    if not validate_file(safe_filename):
        raise DatasetValidationError(
            "Unsupported file format. Please upload CSV or Excel (.csv, .xlsx, .xls)."
        )

    upload_dir = UPLOAD_DIRECTORY.resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)

    extension = Path(safe_filename).suffix.lower()
    stem = _sanitize_upload_stem(safe_filename)
    filename = f"{stem}_{uuid4().hex[:8]}{extension}"
    file_path = (upload_dir / filename).resolve()

    if not is_path_within_directory(file_path, upload_dir):
        raise DatasetValidationError("Resolved upload path escapes storage boundary.")

    total_bytes = 0
    try:
        upload_file.file.seek(0)
        with open(file_path, "wb") as output_file:
            while chunk := upload_file.file.read(1024 * 1024):
                total_bytes += len(chunk)
                if total_bytes > cfg.max_upload_bytes:
                    raise DatasetValidationError(
                        f"File size exceeds maximum allowed limit ({cfg.max_upload_bytes} bytes)."
                    )
                output_file.write(chunk)

        if total_bytes == 0:
            raise DatasetValidationError("Uploaded file is empty (0 bytes).")
    except Exception:
        cleanup_uploaded_file(file_path)
        raise

    return file_path
