from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
import xlrd

from .config import DatasetConfig, get_dataset_config


ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".xls"}

_ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_OLE2_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"


class DatasetValidationError(ValueError):
    """Raised when an uploaded file fails extension, size, signature, or content validation."""


def validate_file(filename: str) -> bool:
    """Validate whether the uploaded filename has a supported extension."""
    if not filename or not isinstance(filename, str):
        return False
    extension = Path(filename).suffix.lower()
    return extension in get_dataset_config().allowed_extensions


def _decode_csv_bytes(raw_bytes: bytes, encodings: tuple[str, ...]) -> tuple[str, str]:
    for encoding in encodings:
        try:
            return raw_bytes.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise DatasetValidationError(
        "CSV file could not be decoded using UTF-8, UTF-8-SIG, CP1252, or Latin-1."
    )


def _detect_csv_delimiter(sample_text: str, allowed_delimiters: str) -> str:
    try:
        dialect = csv.Sniffer().sniff(sample_text, delimiters=allowed_delimiters)
        if dialect.delimiter in allowed_delimiters:
            return dialect.delimiter
    except csv.Error:
        pass
    return ","


def validate_csv_file(
    file_path: Path,
    config: DatasetConfig,
) -> dict[str, Any]:
    raw_bytes = file_path.read_bytes()
    if not raw_bytes or not raw_bytes.strip():
        raise DatasetValidationError("Uploaded CSV file is empty.")

    if b"\x00" in raw_bytes[:8192]:
        raise DatasetValidationError("CSV file appears to be binary rather than plain text.")
    if raw_bytes.startswith(_ZIP_MAGIC) or raw_bytes.startswith(_OLE2_MAGIC):
        raise DatasetValidationError("File signature does not match a plain-text CSV file.")

    text, encoding = _decode_csv_bytes(raw_bytes, config.csv_encodings)
    if not text.strip():
        raise DatasetValidationError("Uploaded CSV file contains no readable content.")

    sample = "\n".join(text.splitlines()[:20])
    delimiter = _detect_csv_delimiter(sample, config.csv_delimiters)

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        rows = list(reader)
    except csv.Error as error:
        raise DatasetValidationError(f"Malformed CSV syntax: {error}") from error

    # Drop leading completely blank lines before header if any; reject empty.
    while rows and all(cell.strip() == "" for cell in rows[0]):
        rows.pop(0)

    if not rows:
        raise DatasetValidationError("Uploaded CSV file contains no header row.")

    header = rows[0]
    col_count = len(header)
    if col_count == 0:
        raise DatasetValidationError("CSV header row contains no columns.")
    if col_count > config.max_columns:
        raise DatasetValidationError(
            f"CSV contains {col_count} columns, exceeding the limit of {config.max_columns}."
        )

    data_rows = rows[1:]
    non_empty_rows = [r for r in data_rows if any(cell.strip() != "" for cell in r)]
    if not non_empty_rows:
        raise DatasetValidationError("Uploaded CSV dataset contains no data rows.")

    if len(data_rows) > config.max_rows:
        raise DatasetValidationError(
            f"CSV contains {len(data_rows)} rows, exceeding the limit of {config.max_rows}."
        )

    for idx, row in enumerate(data_rows, start=2):
        # Allow a completely empty trailing line; reject jagged malformed rows.
        if len(row) == 0 or (len(row) == 1 and row[0] == "" and col_count == 1):
            continue
        if all(cell == "" for cell in row) and len(row) == col_count:
            continue
        if len(row) != col_count:
            raise DatasetValidationError(
                f"Malformed CSV row at line {idx}: expected {col_count} column(s), found {len(row)}."
            )

    return {
        "file_format": "csv",
        "encoding": encoding,
        "delimiter": delimiter,
        "raw_headers": header,
        "row_count": len(data_rows),
        "column_count": col_count,
    }


def validate_xlsx_file(
    file_path: Path,
    sheet_name: str | None,
    config: DatasetConfig,
) -> dict[str, Any]:
    with open(file_path, "rb") as fh:
        header_bytes = fh.read(8)
    if not any(header_bytes.startswith(sig) for sig in _ZIP_MAGIC) or not zipfile.is_zipfile(file_path):
        raise DatasetValidationError("Invalid .xlsx file: signature is not a valid ZIP workbook.")

    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            names = set(zf.namelist())
            if "[Content_Types].xml" not in names or not any(n.startswith("xl/") for n in names):
                raise DatasetValidationError(
                    "Invalid .xlsx file: archive is a ZIP file but not a valid Excel workbook."
                )
    except zipfile.BadZipFile as error:
        raise DatasetValidationError(f"Corrupt .xlsx archive: {error}") from error

    workbook = None
    try:
        workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        sheets = list(workbook.sheetnames)
        if not sheets:
            raise DatasetValidationError("Excel workbook contains no worksheets.")
        if len(sheets) > config.max_sheets:
            raise DatasetValidationError(
                f"Workbook contains {len(sheets)} sheets, exceeding the limit of {config.max_sheets}."
            )

        selected = sheet_name if sheet_name is not None else sheets[0]
        if selected not in sheets:
            raise DatasetValidationError(
                f"Worksheet '{selected}' not found. Available sheets: {', '.join(sheets)}."
            )

        ws = workbook[selected]
        row_iter = ws.iter_rows(values_only=True)
        first_row = next(row_iter, None)
        if first_row is None:
            raise DatasetValidationError(f"Worksheet '{selected}' is empty.")

        raw_headers = list(first_row)
        # Trim trailing None cells beyond last non-None header if row is padded,
        # while keeping interior blank headers.
        while raw_headers and raw_headers[-1] is None:
            raw_headers.pop()
        if not raw_headers:
            raise DatasetValidationError(f"Worksheet '{selected}' has an empty header row.")
        if len(raw_headers) > config.max_columns:
            raise DatasetValidationError(
                f"Worksheet '{selected}' has {len(raw_headers)} columns, exceeding the limit of {config.max_columns}."
            )

        data_row_count = 0
        non_empty_data_rows = 0
        for row in row_iter:
            data_row_count += 1
            if data_row_count > config.max_rows:
                raise DatasetValidationError(
                    f"Worksheet '{selected}' exceeds the maximum limit of {config.max_rows} rows."
                )
            if any(cell is not None and str(cell).strip() != "" for cell in row[: len(raw_headers)]):
                non_empty_data_rows += 1

        if non_empty_data_rows == 0:
            raise DatasetValidationError(f"Worksheet '{selected}' contains no data rows.")

        return {
            "file_format": "xlsx",
            "available_sheets": sheets,
            "selected_sheet": selected,
            "raw_headers": raw_headers,
            "row_count": data_row_count,
            "column_count": len(raw_headers),
        }
    except DatasetValidationError:
        raise
    except Exception as error:
        raise DatasetValidationError(f"Unable to read .xlsx workbook: {error}") from error
    finally:
        if workbook is not None:
            try:
                workbook.close()
            except Exception:
                pass


def validate_xls_file(
    file_path: Path,
    sheet_name: str | None,
    config: DatasetConfig,
) -> dict[str, Any]:
    with open(file_path, "rb") as fh:
        header_bytes = fh.read(8)
    if header_bytes != _OLE2_MAGIC:
        raise DatasetValidationError("Invalid .xls file: signature does not match legacy Excel OLE2 format.")

    workbook = None
    try:
        workbook = xlrd.open_workbook(str(file_path), on_demand=True)
        sheets = list(workbook.sheet_names())
        if not sheets:
            raise DatasetValidationError("Excel (.xls) workbook contains no worksheets.")
        if len(sheets) > config.max_sheets:
            raise DatasetValidationError(
                f"Workbook contains {len(sheets)} sheets, exceeding the limit of {config.max_sheets}."
            )

        selected = sheet_name if sheet_name is not None else sheets[0]
        if selected not in sheets:
            raise DatasetValidationError(
                f"Worksheet '{selected}' not found. Available sheets: {', '.join(sheets)}."
            )

        ws = workbook.sheet_by_name(selected)
        if ws.nrows == 0 or ws.ncols == 0:
            raise DatasetValidationError(f"Worksheet '{selected}' is empty.")
        if ws.ncols > config.max_columns:
            raise DatasetValidationError(
                f"Worksheet '{selected}' has {ws.ncols} columns, exceeding the limit of {config.max_columns}."
            )
        data_rows = ws.nrows - 1
        if data_rows <= 0:
            raise DatasetValidationError(f"Worksheet '{selected}' contains no data rows.")
        if data_rows > config.max_rows:
            raise DatasetValidationError(
                f"Worksheet '{selected}' has {data_rows} rows, exceeding the limit of {config.max_rows}."
            )

        raw_headers = [ws.cell_value(0, col_idx) for col_idx in range(ws.ncols)]
        has_data = any(
            str(ws.cell_value(r, c)).strip() != ""
            for r in range(1, ws.nrows)
            for c in range(ws.ncols)
        )
        if not has_data:
            raise DatasetValidationError(f"Worksheet '{selected}' contains no data rows.")

        return {
            "file_format": "xls",
            "available_sheets": sheets,
            "selected_sheet": selected,
            "raw_headers": raw_headers,
            "row_count": data_rows,
            "column_count": ws.ncols,
        }
    except DatasetValidationError:
        raise
    except Exception as error:
        raise DatasetValidationError(f"Unable to read .xls workbook: {error}") from error
    finally:
        if workbook is not None:
            try:
                workbook.release_resources()
            except Exception:
                pass


def validate_uploaded_file_content(
    file_path: Path | str,
    original_filename: str,
    sheet_name: str | None = None,
    config: DatasetConfig | None = None,
) -> dict[str, Any]:
    """Validate extension, file size, binary signature, headers, and row/column limits."""
    cfg = config or get_dataset_config()
    path = Path(file_path)

    if not original_filename or not validate_file(original_filename):
        raise DatasetValidationError(
            "Unsupported file format. Upload CSV, XLSX, or XLS files only."
        )

    if not path.exists() or not path.is_file():
        raise DatasetValidationError("Uploaded file could not be located on disk.")

    size = path.stat().st_size
    if size == 0:
        raise DatasetValidationError("Uploaded file is empty (0 bytes).")
    if size > cfg.max_upload_bytes:
        raise DatasetValidationError(
            f"File size ({size} bytes) exceeds maximum allowed limit ({cfg.max_upload_bytes} bytes)."
        )

    extension = Path(original_filename).suffix.lower()
    if extension == ".csv":
        info = validate_csv_file(path, cfg)
    elif extension == ".xlsx":
        info = validate_xlsx_file(path, sheet_name, cfg)
    elif extension == ".xls":
        info = validate_xls_file(path, sheet_name, cfg)
    else:
        raise DatasetValidationError("Unsupported file format.")

    info["file_size_bytes"] = size
    return info
