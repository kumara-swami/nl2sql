from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile

from .validator import validate_file


UPLOAD_DIRECTORY = Path("uploaded_datasets")


def save_uploaded_file(upload_file: UploadFile) -> Path:

    if not upload_file.filename:
        raise ValueError("Filename is missing.")

    if not validate_file(upload_file.filename):
        raise ValueError(
            "Unsupported file format. Please upload CSV or Excel."
        )

    UPLOAD_DIRECTORY.mkdir(
        parents=True,
        exist_ok=True
    )

    safe_filename = Path(upload_file.filename).name

    extension = Path(safe_filename).suffix.lower()

    filename = (
        f"{Path(safe_filename).stem}_{uuid4().hex[:8]}"
        f"{extension}"
    )

    file_path = UPLOAD_DIRECTORY / filename

    with open(file_path, "wb") as output_file:
        while chunk := upload_file.file.read(1024 * 1024):
            output_file.write(chunk)

    return file_path