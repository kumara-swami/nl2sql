from __future__ import annotations

import re
from typing import Any

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import NullPool


class SchemaAnalyzer:
    """Build a structured, conservative profile of an uploaded SQLite database.

    The analyzer preserves physical table/column names exactly. Normalized names
    are additional metadata only and must never be used as SQL identifiers.
    Declared foreign keys and value-inferred relationships are kept separate.
    """

    def __init__(self, database_path: str):
        self.database_path = str(database_path)
        self.engine = create_engine(f"sqlite:///{self.database_path}", poolclass=NullPool)
        self._dialect = self.engine.dialect

    @staticmethod
    def normalize_identifier(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", str(value).strip().casefold())

    @staticmethod
    def _semantic_type(name: str, declared_type: str) -> str:
        n = name.casefold()
        t = declared_type.casefold()
        if any(k in n for k in ("date", "time", "timestamp")):
            return "datetime"
        if any(k in n for k in ("email", "e_mail")):
            return "email"
        if any(k in n for k in ("phone", "mobile", "contact")):
            return "phone_or_contact"
        if n == "id" or n.endswith("_id") or any(k in n for k in ("code", "key")):
            return "identifier"
        if "int" in t:
            return "integer"
        if any(k in t for k in ("real", "float", "double", "decimal", "numeric")):
            return "numeric"
        if any(k in t for k in ("char", "text", "clob")):
            return "text"
        return "unknown"

    def _quote(self, identifier: str) -> str:
        return self._dialect.identifier_preparer.quote(identifier)

    def analyze(
        self,
        existing_schema: dict[str, Any] | None = None,
        allowed_tables: set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        inspector = inspect(self.engine)
        tables = sorted(t for t in inspector.get_table_names() if not t.startswith("sqlite_"))
        if allowed_tables is not None:
            allowed_set = set(allowed_tables)
            tables = [t for t in tables if t in allowed_set]
        profiles: dict[str, Any] = {}
        declared_relationships: list[dict[str, Any]] = []

        with self.engine.connect() as conn:
            for table in tables:
                qtable = self._quote(table)
                row_count = int(conn.execute(text(f"SELECT COUNT(*) FROM {qtable}")).scalar_one())
                pk_info = inspector.get_pk_constraint(table) or {}
                pk_cols = set(pk_info.get("constrained_columns") or [])
                fk_info = inspector.get_foreign_keys(table) or []
                columns: list[dict[str, Any]] = []

                for col in inspector.get_columns(table):
                    name = col["name"]
                    qcol = self._quote(name)
                    stats_sql = (
                        f"SELECT COUNT({qcol}), COUNT(DISTINCT {qcol}) "
                        f"FROM {qtable}"
                    )
                    non_null_count, distinct_count = conn.execute(text(stats_sql)).one()
                    null_count = row_count - int(non_null_count)
                    uniqueness = (
                        round(int(distinct_count) / int(non_null_count), 4)
                        if non_null_count else None
                    )
                    columns.append({
                        "name": name,
                        "normalized_name": self.normalize_identifier(name),
                        "declared_type": str(col.get("type", "")),
                        "semantic_type": self._semantic_type(name, str(col.get("type", ""))),
                        "nullable": bool(col.get("nullable", True)),
                        "primary_key": name in pk_cols,
                        "row_count": row_count,
                        "non_null_count": int(non_null_count),
                        "null_count": null_count,
                        "distinct_count": int(distinct_count),
                        "uniqueness_ratio": uniqueness,
                    })

                for fk in fk_info:
                    local = fk.get("constrained_columns") or []
                    remote = fk.get("referred_columns") or []
                    declared_relationships.append({
                        "source": "declared_foreign_key",
                        "table": table,
                        "columns": local,
                        "references_table": fk.get("referred_table"),
                        "references_columns": remote,
                    })

                profiles[table] = {"row_count": row_count, "columns": columns}

        inferred = []
        for rel in (existing_schema or {}).get("_relationships", []):
            if not isinstance(rel, dict):
                continue
            inferred.append({
                **rel,
                "source": "inferred_candidate",
                "is_declared_foreign_key": False,
            })

        return {
            "version": 1,
            "database": self.database_path,
            "tables": profiles,
            "relationships": {
                "declared": declared_relationships,
                "inferred_candidates": inferred,
            },
            "safety_notes": [
                "Physical identifiers are preserved exactly; normalized names are descriptive only.",
                "Inferred relationships are candidates, not guaranteed foreign keys.",
                "Do not join on a candidate relationship when multiple plausible keys conflict.",
            ],
        }

    def close(self) -> None:
        self.engine.dispose()
