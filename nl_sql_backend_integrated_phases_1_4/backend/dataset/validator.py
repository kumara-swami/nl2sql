from pathlib import Path


ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".xls"}


def validate_file(filename: str) -> bool:
    """
    Validate whether the uploaded file has a supported extension.
    """

    extension = Path(filename).suffix.lower()

    return extension in ALLOWED_EXTENSIONS