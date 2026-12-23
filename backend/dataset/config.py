from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DatasetConfig:
    """Conservative resource limits for an 8 GB RAM CPU-based machine."""

    max_upload_bytes: int = 25 * 1024 * 1024  # 25 MB
    max_rows: int = 100_000
    max_columns: int = 200
    max_sheets: int = 20
    max_sample_values: int = 20
    allowed_extensions: frozenset[str] = frozenset({".csv", ".xlsx", ".xls"})
    csv_encodings: tuple[str, ...] = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
    csv_delimiters: str = ",;\t|"


DEFAULT_DATASET_CONFIG = DatasetConfig()


def get_dataset_config() -> DatasetConfig:
    """Return the active dataset validation and processing limits."""
    return DEFAULT_DATASET_CONFIG
