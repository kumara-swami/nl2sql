from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile

from .config import DatasetConfig, get_dataset_config
from .validator import DatasetValidationError, validate_file
from storage.paths import get_upload_directory


UPLOAD_DIRECTORY = get_upload_directory()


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

    if not upload_file.filename:
        raise DatasetValidationError("Filename is missing.")

    if not validate_file(upload_file.filename):
        raise DatasetValidationError(
            "Unsupported file format. Please upload CSV or Excel (.csv, .xlsx, .xls)."
        )

    UPLOAD_DIRECTORY.mkdir(parents=True, exist_ok=True)

    safe_filename = Path(upload_file.filename).name
    extension = Path(safe_filename).suffix.lower()
    stem = Path(safe_filename).stem or "dataset"
    filename = f"{stem}_{uuid4().hex[:8]}{extension}"
    file_path = (UPLOAD_DIRECTORY / filename).resolve()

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
