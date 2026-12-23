from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re

import pandas as pd
from sqlalchemy import create_engine, inspect
from sqlalchemy.pool import NullPool

from storage.paths import get_database_directory, get_default_database_path


DATABASE_DIRECTORY = get_database_directory()
DATABASE_PATH = get_default_database_path()


def refresh_storage_paths() -> tuple[Path, Path]:
    """Re-evaluate database directory and default path from environment variables."""
    global DATABASE_DIRECTORY
    global DATABASE_PATH
    DATABASE_DIRECTORY = get_database_directory()
    DATABASE_PATH = get_default_database_path()
    return DATABASE_DIRECTORY, DATABASE_PATH


def get_database_engine(database_path: str | Path | None = None):
    target_path = Path(database_path) if database_path is not None else DATABASE_PATH
    target_path.parent.mkdir(parents=True, exist_ok=True)

    database_url = f"sqlite:///{target_path}"

    # NullPool ensures SQLite connections close immediately after each
    # operation rather than remaining pooled and locking files on Windows.
    return create_engine(database_url, poolclass=NullPool)


def dispose_engine(engine) -> None:
    """Safely dispose a SQLAlchemy engine if provided."""
    if engine is not None:
        engine.dispose()


@contextmanager
def database_engine_scope(database_path: str | Path | None = None):
    """Yield a short-lived SQLAlchemy engine and dispose it on exit."""
    engine = get_database_engine(database_path)
    try:
        yield engine
    finally:
        dispose_engine(engine)


def ensure_sqlite_database_file(database_path: str | Path) -> Path:
    """Create an empty SQLite database file if it does not yet exist."""
    target_path = Path(database_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with database_engine_scope(target_path) as engine:
        with engine.connect():
            pass
    return target_path


def generate_table_name(filename: str, existing_tables=None) -> str:
    """Generate a safe SQLite table name from a filename."""
    existing_set = {str(t).casefold() for t in (existing_tables or [])}

    name = Path(filename).stem.lower()
    name = re.sub(r"[^a-z0-9_]+", "_", name)
    name = name.strip("_")

    if not name:
        name = "dataset"

    if name[0].isdigit():
        name = f"table_{name}"

    if name.startswith("sqlite_"):
        name = f"ds_{name}"

    base_name = name
    counter = 1

    while name.casefold() in existing_set:
        counter += 1
        name = f"{base_name}_{counter}"

    return name


def create_database(
    dataframe: pd.DataFrame,
    table_name: str = "dataset",
    database_path: str | Path | None = None,
):
    """Create or replace a table in the target SQLite database."""
    target_path = Path(database_path) if database_path is not None else DATABASE_PATH
    engine = get_database_engine(target_path)

    try:
        with engine.begin() as connection:
            dataframe.to_sql(
                table_name,
                con=connection,
                if_exists="replace",
                index=False,
            )
    except Exception:
        dispose_engine(engine)
        raise

    return target_path, engine


def add_dataset_table(
    dataframe: pd.DataFrame,
    table_name: str,
    database_path: str | Path | None = None,
):
    """Add a new dataset as a separate table without overwriting existing tables."""
    target_path = Path(database_path) if database_path is not None else DATABASE_PATH
    engine = get_database_engine(target_path)

    try:
        existing_tables = inspect(engine).get_table_names()

        if table_name in existing_tables:
            raise ValueError(
                f"Table '{table_name}' already exists."
            )

        with engine.begin() as connection:
            dataframe.to_sql(
                table_name,
                con=connection,
                if_exists="fail",
                index=False,
            )
    except Exception:
        dispose_engine(engine)
        raise

    return target_path, engine


def drop_table_if_exists(
    table_name: str,
    database_path: str | Path | None = None,
) -> None:
    """Safely drop a table during rollback cleanup."""
    if not table_name:
        return
    with database_engine_scope(database_path) as engine:
        preparer = engine.dialect.identifier_preparer
        quoted = preparer.quote(table_name)
        with engine.begin() as connection:
            connection.exec_driver_sql(f"DROP TABLE IF EXISTS {quoted}")
