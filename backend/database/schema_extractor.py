from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import NullPool

from intelligence.relationship_discovery import RelationshipDiscoveryEngine
from intelligence.semantic_linker import (
    classify_type_affinity,
    infer_column_role,
    tokenize_identifier,
)


# In-process schema profile cache keyed by (resolved_db_path, tuple(table_names), fingerprint).
_SCHEMA_PROFILE_CACHE: dict[tuple[str, tuple[str, ...], str], dict[str, Any]] = {}


def clear_schema_cache() -> None:
    """Clear the in-process dynamic schema extraction cache."""
    _SCHEMA_PROFILE_CACHE.clear()


class SchemaExtractor:
    """
    Extract dynamic SQLite database schema, bounded column/table profiling
    statistics, schema fingerprints, and multi-evidence relationship candidates.
    """

    SAMPLE_LIMIT = 20
    RELATIONSHIP_SAMPLE_LIMIT = 5000
    MIN_OVERLAP_RATIO = 0.90
    MIN_UNIQUENESS_RATIO = 0.98

    def __init__(
        self,
        database_path: str,
        workspace_id: str = "default",
    ):
        self.database_path = str(Path(database_path).resolve())
        self.workspace_id = str(workspace_id or "default")
        self.database_url = f"sqlite:///{self.database_path}"
        self.engine = create_engine(self.database_url, poolclass=NullPool)

    def close(self) -> None:
        self.engine.dispose()

    @staticmethod
    def _normalize_identifier(value: str) -> str:
        value = str(value).strip().casefold()
        return re.sub(r"[^a-z0-9]+", "", value)

    @staticmethod
    def _normalize_value(value: Any) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip().casefold()
        return normalized if normalized else None

    def _quoted_identifier(self, identifier: str) -> str:
        return self.engine.dialect.identifier_preparer.quote(identifier)

    @staticmethod
    def _types_compatible(left_type: str, right_type: str) -> bool:
        numeric_tokens = ("INT", "REAL", "FLOAT", "DOUBLE", "NUMERIC", "DECIMAL")
        lt = str(left_type or "").upper()
        rt = str(right_type or "").upper()
        left_numeric = any(tok in lt for tok in numeric_tokens)
        right_numeric = any(tok in rt for tok in numeric_tokens)
        return left_numeric == right_numeric

    def _get_sample_values(self, table_name: str, column_name: str) -> list[str]:
        try:
            qt = self._quoted_identifier(table_name)
            qc = self._quoted_identifier(column_name)
            query = text(
                f"SELECT DISTINCT {qc} FROM {qt} WHERE {qc} IS NOT NULL LIMIT :sample_limit"
            )
            with self.engine.connect() as connection:
                rows = connection.execute(query, {"sample_limit": self.SAMPLE_LIMIT}).fetchall()
            return [str(row[0]) for row in rows if row[0] is not None]
        except Exception:
            return []

    def _get_column_stats(self, table_name: str, column_name: str) -> dict[str, Any]:
        """Collect bounded column counts and sample values via concise SQL queries."""
        try:
            qt = self._quoted_identifier(table_name)
            qc = self._quoted_identifier(column_name)
            with self.engine.connect() as conn:
                total_rows, non_null_rows, distinct_count = conn.execute(
                    text(f"SELECT COUNT(*), COUNT({qc}), COUNT(DISTINCT {qc}) FROM {qt}")
                ).one()
            total_int = int(total_rows or 0)
            non_null_int = int(non_null_rows or 0)
            distinct_int = int(distinct_count or 0)
            missing_count = max(0, total_int - non_null_int)
            null_proportion = round(missing_count / total_int, 4) if total_int > 0 else 0.0
            uniqueness_ratio = round(distinct_int / non_null_int, 4) if non_null_int > 0 else 0.0
            return {
                "row_count": total_int,
                "non_null_count": non_null_int,
                "missing_count": missing_count,
                "null_proportion": null_proportion,
                "distinct_count": distinct_int,
                "uniqueness_ratio": uniqueness_ratio,
                "cardinality_estimate": distinct_int,
            }
        except Exception:
            return {
                "row_count": 0,
                "non_null_count": 0,
                "missing_count": 0,
                "null_proportion": 0.0,
                "distinct_count": 0,
                "uniqueness_ratio": 0.0,
                "cardinality_estimate": 0,
            }

    def _compute_structural_fingerprint(
        self,
        inspector: Any,
        table_names: list[str],
    ) -> str:
        """Compute deterministic SHA-256[:16] fingerprint across table DDL + row counts."""
        parts: list[dict[str, Any]] = []
        with self.engine.connect() as conn:
            for tbl in sorted(table_names):
                qt = self._quoted_identifier(tbl)
                try:
                    row_cnt = int(conn.execute(text(f"SELECT COUNT(*) FROM {qt}")).scalar_one())
                except Exception:
                    row_cnt = -1
                cols = [
                    (c["name"], str(c.get("type", "")), bool(c.get("nullable", True)))
                    for c in inspector.get_columns(tbl)
                ]
                pk = (inspector.get_pk_constraint(tbl) or {}).get("constrained_columns") or []
                fks = [
                    (
                        fk.get("constrained_columns") or [],
                        fk.get("referred_table"),
                        fk.get("referred_columns") or [],
                    )
                    for fk in (inspector.get_foreign_keys(tbl) or [])
                ]
                parts.append({
                    "table": tbl,
                    "row_count": row_cnt,
                    "columns": cols,
                    "pk": list(pk),
                    "fks": fks,
                })
        raw = json.dumps(parts, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def extract(
        self,
        allowed_tables: set[str] | list[str] | None = None,
        dataset_metadata_by_table: dict[str, dict[str, Any]] | None = None,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        inspector = inspect(self.engine)

        raw_table_names = [
            name
            for name in inspector.get_table_names()
            if not str(name).startswith("sqlite_")
        ]

        if allowed_tables is not None:
            allowed_set = set(allowed_tables)
            table_names = sorted(name for name in raw_table_names if name in allowed_set)
        else:
            table_names = sorted(raw_table_names)

        schema_fp = self._compute_structural_fingerprint(inspector, table_names)
        cache_key = (self.database_path, tuple(table_names), schema_fp)
        if use_cache and cache_key in _SCHEMA_PROFILE_CACHE and not dataset_metadata_by_table:
            return json.loads(json.dumps(_SCHEMA_PROFILE_CACHE[cache_key]))

        schema: dict[str, Any] = {}
        meta_map = dataset_metadata_by_table or {}

        for table_name in table_names:
            columns = inspector.get_columns(table_name)
            pk_info = inspector.get_pk_constraint(table_name) or {}
            pk_columns = set(pk_info.get("constrained_columns") or [])
            foreign_keys = inspector.get_foreign_keys(table_name) or []
            fk_col_set = {
                str(col)
                for fk in foreign_keys
                for col in (fk.get("constrained_columns") or [])
            }

            qt = self._quoted_identifier(table_name)
            with self.engine.connect() as conn:
                row_count = int(conn.execute(text(f"SELECT COUNT(*) FROM {qt}")).scalar_one())

            ds_meta = meta_map.get(table_name, {})
            col_mapping_by_sql = {
                str(m.get("sql_name")): m.get("original_name")
                for m in (ds_meta.get("column_mapping") or [])
                if isinstance(m, dict) and m.get("sql_name")
            }

            table_columns: list[dict[str, Any]] = []
            for column in columns:
                column_name = column["name"]
                column_type = str(column.get("type", ""))
                stats = self._get_column_stats(table_name, column_name)
                sample_values = self._get_sample_values(table_name, column_name)
                is_pk = column_name in pk_columns
                is_fk = column_name in fk_col_set
                role = infer_column_role(
                    column_name=column_name,
                    declared_type=column_type,
                    is_primary_key=is_pk,
                    is_foreign_key=is_fk,
                    uniqueness_ratio=stats["uniqueness_ratio"],
                )
                table_columns.append({
                    "name": column_name,
                    "original_name": col_mapping_by_sql.get(column_name, column_name),
                    "normalized_name": self._normalize_identifier(column_name),
                    "type": column_type,
                    "inferred_type": classify_type_affinity(column_type),
                    "nullable": bool(column.get("nullable", True)),
                    "primary_key": is_pk,
                    "foreign_key": is_fk,
                    "missing_count": stats["missing_count"],
                    "null_proportion": stats["null_proportion"],
                    "distinct_count": stats["distinct_count"],
                    "uniqueness_ratio": stats["uniqueness_ratio"],
                    "cardinality_estimate": stats["cardinality_estimate"],
                    "key_role": role,
                    "semantic_tokens": tokenize_identifier(column_name),
                    "sample_values": sample_values,
                })

            tbl_fp_src = json.dumps(
                {
                    "table": table_name,
                    "rows": row_count,
                    "cols": [(c["name"], c["type"], c["primary_key"]) for c in table_columns],
                },
                sort_keys=True,
            )
            tbl_fp = hashlib.sha256(tbl_fp_src.encode("utf-8")).hexdigest()[:16]

            schema[table_name] = {
                "workspace_id": self.workspace_id,
                "dataset_id": ds_meta.get("dataset_id"),
                "original_filename": ds_meta.get("original_filename"),
                "table_name": table_name,
                "row_count": row_count,
                "column_count": len(table_columns),
                "primary_keys": sorted(pk_columns),
                "schema_fingerprint": tbl_fp,
                "columns": table_columns,
                "foreign_keys": [
                    {
                        "column": foreign_key.get("constrained_columns") or [],
                        "references_table": foreign_key.get("referred_table"),
                        "references_column": foreign_key.get("referred_columns") or [],
                    }
                    for foreign_key in foreign_keys
                ],
            }

        discovery = RelationshipDiscoveryEngine(
            engine=self.engine,
            workspace_id=self.workspace_id,
            sample_limit=self.RELATIONSHIP_SAMPLE_LIMIT,
        )
        discovered = discovery.discover(
            table_names=table_names,
            schema=schema,
            schema_fingerprint=schema_fp,
        )
        schema["_relationships"] = discovered["inferred_relationships"]
        schema["_declared_relationships"] = discovered["declared_relationships"]
        schema["_schema_fingerprint"] = schema_fp
        schema["_workspace_id"] = self.workspace_id

        if use_cache and not dataset_metadata_by_table:
            _SCHEMA_PROFILE_CACHE[cache_key] = json.loads(json.dumps(schema))

        return schema


def extract_schema(
    database_path: str,
    allowed_tables: set[str] | list[str] | None = None,
    workspace_id: str = "default",
    dataset_metadata_by_table: dict[str, dict[str, Any]] | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    extractor = SchemaExtractor(database_path, workspace_id=workspace_id)
    try:
        return extractor.extract(
            allowed_tables=allowed_tables,
            dataset_metadata_by_table=dataset_metadata_by_table,
            use_cache=use_cache,
        )
    finally:
        extractor.close()
