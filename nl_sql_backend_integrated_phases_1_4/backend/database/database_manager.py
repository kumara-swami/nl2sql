from pathlib import Path
import re

import pandas as pd
from sqlalchemy import create_engine, inspect


DATABASE_DIRECTORY = Path("databases")
DATABASE_PATH = DATABASE_DIRECTORY / "nl_to_sql.db"


def get_database_engine():
    DATABASE_DIRECTORY.mkdir(parents=True, exist_ok=True)

    database_url = f"sqlite:///{DATABASE_PATH}"

    return create_engine(database_url)


def generate_table_name(filename: str, existing_tables=None):
    """
    Generate a safe SQLite table name from a filename.
    """

    existing_tables = existing_tables or []

    name = Path(filename).stem.lower()

    name = re.sub(r"[^a-z0-9_]+", "_", name)
    name = name.strip("_")

    if not name:
        name = "dataset"

    if name[0].isdigit():
        name = f"table_{name}"

    base_name = name
    counter = 1

    while name in existing_tables:
        name = f"{base_name}_{counter}"
        counter += 1

    return name


def create_database(
    dataframe: pd.DataFrame,
    table_name: str = "dataset"
):
    """
    Create or update the SQLite database without
    replacing other uploaded tables.
    """

    engine = get_database_engine()

    dataframe.to_sql(
        table_name,
        con=engine,
        if_exists="replace",
        index=False
    )

    return DATABASE_PATH, engine


def add_dataset_table(
    dataframe: pd.DataFrame,
    table_name: str
):
    """
    Add a new dataset as a separate table.
    Existing tables are preserved.
    """

    engine = get_database_engine()

    existing_tables = inspect(engine).get_table_names()

    if table_name in existing_tables:
        raise ValueError(
            f"Table '{table_name}' already exists."
        )

    dataframe.to_sql(
        table_name,
        con=engine,
        if_exists="fail",
        index=False
    )

    return DATABASE_PATH, engine