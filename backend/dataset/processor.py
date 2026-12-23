from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from .column_normalizer import normalize_columns
from .config import DatasetConfig, get_dataset_config
from .validator import DatasetValidationError, validate_uploaded_file_content


def process_dataset(
    file_path: str,
    extension: str,
    sheet_name: str | None = None,
    original_filename: str | None = None,
    config: DatasetConfig | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """
    Validate and read a CSV or Excel dataset into a DataFrame with
    deterministic column normalization and transparent metadata.

    Missing-value policy:
      - Blank/NaN cells remain missing (mapped to SQL NULL on import).
      - No silent mean/median/mode imputation or row deletion is performed.
      - Completely empty rows and duplicate rows are counted in metadata.
    """
    cfg = config or get_dataset_config()
    path = Path(file_path)
    ext = (extension or path.suffix).lower()
    if not ext.startswith("."):
        ext = f".{ext}"

    effective_name = original_filename or f"dataset{ext}"
    validation_info = validate_uploaded_file_content(
        path,
        original_filename=effective_name,
        sheet_name=sheet_name,
        config=cfg,
    )

    raw_headers = validation_info["raw_headers"]
    sql_columns, column_mapping = normalize_columns(raw_headers)

    if ext == ".csv":
        dataframe = pd.read_csv(
            path,
            encoding=validation_info["encoding"],
            sep=validation_info["delimiter"],
            header=None,
            skiprows=1,
            names=sql_columns,
            dtype=None,
            keep_default_na=True,
            na_values=["", "NA", "N/A", "null", "NULL", "None"],
        )
    elif ext in {".xlsx", ".xls"}:
        selected_sheet = validation_info["selected_sheet"]
        engine = "openpyxl" if ext == ".xlsx" else "xlrd"
        dataframe = pd.read_excel(
            path,
            sheet_name=selected_sheet,
            header=None,
            skiprows=1,
            engine=engine,
        )
        # Align DataFrame width to validated header width without dropping columns.
        if dataframe.shape[1] > len(sql_columns):
            dataframe = dataframe.iloc[:, : len(sql_columns)]
        elif dataframe.shape[1] < len(sql_columns):
            for extra_idx in range(dataframe.shape[1], len(sql_columns)):
                dataframe[extra_idx] = None
        dataframe.columns = sql_columns
    else:
        raise DatasetValidationError("Unsupported file format.")

    if len(dataframe) > cfg.max_rows:
        raise DatasetValidationError(
            f"Dataset contains {len(dataframe)} rows, exceeding the limit of {cfg.max_rows}."
        )
    if len(dataframe.columns) > cfg.max_columns:
        raise DatasetValidationError(
            f"Dataset contains {len(dataframe.columns)} columns, exceeding the limit of {cfg.max_columns}."
        )

    if dataframe.empty or len(dataframe) == 0:
        raise DatasetValidationError("Uploaded dataset contains no data records.")

    # Normalize whitespace-only string cells to missing (SQL NULL) transparently
    # without imputing or deleting rows.
    for col in dataframe.columns:
        if dataframe[col].dtype == object or str(dataframe[col].dtype) in ("str", "string"):
            dataframe[col] = dataframe[col].map(
                lambda v: None if isinstance(v, str) and v.strip() == "" else v
            )

    completely_empty_rows = int(dataframe.isna().all(axis=1).sum())
    duplicate_rows = int(dataframe.duplicated().sum())

    missing_values = {
        col: int(dataframe[col].isna().sum())
        for col in dataframe.columns
    }
    data_types = {
        col: str(dataframe[col].dtype)
        for col in dataframe.columns
    }
    unique_value_estimates = {
        col: int(dataframe[col].nunique(dropna=True))
        for col in dataframe.columns
    }
    sample_values = {
        col: [
            str(v)[:60]
            for v in dataframe[col].dropna().unique()[: cfg.max_sample_values]
        ]
        for col in dataframe.columns
    }

    information: dict[str, Any] = {
        "original_filename": effective_name,
        "file_format": validation_info["file_format"],
        "file_size_bytes": validation_info["file_size_bytes"],
        "rows": int(len(dataframe)),
        "columns": int(len(dataframe.columns)),
        "column_names": list(dataframe.columns),
        "original_column_names": [m["original_name"] for m in column_mapping],
        "column_mapping": column_mapping,
        "data_types": data_types,
        "missing_values": missing_values,
        "duplicate_rows": duplicate_rows,
        "completely_empty_rows": completely_empty_rows,
        "unique_value_estimates": unique_value_estimates,
        "sample_values": sample_values,
        "selected_sheet": validation_info.get("selected_sheet"),
        "available_sheets": validation_info.get("available_sheets", []),
        "missing_value_policy": "Preserved as SQL NULL; no silent imputation or row deletion.",
    }

    return dataframe, information
