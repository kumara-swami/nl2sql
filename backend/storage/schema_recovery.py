from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import inspect

from database import database_manager
from database.schema_extractor import extract_schema
from intelligence.relationship_graph import WorkspaceRelationshipGraph
from intelligence.schema_analyzer import SchemaAnalyzer
from .paths import validate_workspace_database_path
from .registry import DatasetRegistry, WorkspaceRecoveryError


def recover_workspace_state(
    registry: DatasetRegistry,
    workspace_id: str = DatasetRegistry.DEFAULT_WORKSPACE_ID,
) -> dict[str, Any]:
    """
    Recover authoritative workspace database path, active tables, schema,
    schema profile, persisted relationship decisions, and relationship graph
    directly from the persistent registry and SQLite DB.
    """
    workspace = registry.get_workspace(workspace_id)
    try:
        db_path = validate_workspace_database_path(
            workspace["database_path"],
            allowed_roots=[
                registry.workspaces_dir,
                registry.registry_path.parent,
                database_manager.DATABASE_DIRECTORY,
            ],
            allowed_exact_paths=[database_manager.DATABASE_PATH],
            must_exist=True,
        )
    except ValueError as exc:
        raise WorkspaceRecoveryError(
            f"Database file for workspace '{workspace_id}' is unavailable or outside storage boundaries."
        ) from exc

    with database_manager.database_engine_scope(db_path) as engine:
        physical_tables = [
            t for t in inspect(engine).get_table_names()
            if not str(t).startswith("sqlite_")
        ]
    physical_set = set(physical_tables)

    active_datasets = registry.list_datasets(workspace_id=workspace_id, include_deleted=False)
    all_registered = registry.get_all_registered_table_names(workspace_id=workspace_id)

    missing_tables = [
        ds["table_name"] for ds in active_datasets
        if ds["table_name"] not in physical_set
    ]
    unregistered_tables = [
        tbl for tbl in physical_tables
        if tbl not in all_registered
    ]
    active_present_tables = [
        ds["table_name"] for ds in active_datasets
        if ds["table_name"] in physical_set
    ]

    if not active_present_tables:
        # Sync empty active table set so previously persisted relationships become stale cleanly.
        persisted_rels = registry.sync_discovered_relationships(
            workspace_id=workspace_id,
            discovered_relationships=[],
            table_fingerprints={},
            schema_fingerprint="",
        )
        empty_graph = WorkspaceRelationshipGraph(
            workspace_id=workspace_id,
            tables=[],
            relationships=persisted_rels,
            schema_fingerprint="",
        )
        return {
            "workspace": workspace,
            "database_path": db_path,
            "active_datasets": active_datasets,
            "active_tables": [],
            "missing_tables": missing_tables,
            "unregistered_tables": unregistered_tables,
            "consistency_ok": len(missing_tables) == 0,
            "schema": {},
            "schema_profile": None,
            "relationships": [],
            "relationship_graph": empty_graph,
        }

    allowed = set(active_present_tables)
    meta_by_table = {ds["table_name"]: ds for ds in active_datasets if ds["table_name"] in allowed}
    schema = extract_schema(
        str(db_path),
        allowed_tables=allowed,
        workspace_id=workspace_id,
        dataset_metadata_by_table=meta_by_table,
    )

    table_fingerprints = {
        tbl: str(schema[tbl].get("schema_fingerprint") or "")
        for tbl in active_present_tables
        if tbl in schema
    }
    schema_fp = str(schema.get("_schema_fingerprint") or "")

    discovered_all = (
        list(schema.get("_declared_relationships") or [])
        + list(schema.get("_relationships") or [])
    )
    persisted_rels = registry.sync_discovered_relationships(
        workspace_id=workspace_id,
        discovered_relationships=discovered_all,
        table_fingerprints=table_fingerprints,
        schema_fingerprint=schema_fp,
    )

    # Project persisted statuses onto schema metadata so QueryPlanner,
    # PromptBuilder, and SQLValidationGate share one authoritative view.
    non_stale_rels = [r for r in persisted_rels if r.get("status") != "stale"]
    schema["_relationships"] = [
        r for r in non_stale_rels if r.get("relationship_type") != "declared_foreign_key"
    ]
    schema["_declared_relationships"] = [
        r for r in non_stale_rels if r.get("relationship_type") == "declared_foreign_key"
    ]
    schema["_persisted_relationships"] = non_stale_rels
    schema["_all_discovered_ids"] = {
        str(r["relationship_id"])
        for r in discovered_all
        if isinstance(r, dict) and r.get("relationship_id")
    }
    schema["_workspace_id"] = workspace_id

    graph = WorkspaceRelationshipGraph(
        workspace_id=workspace_id,
        tables=active_present_tables,
        relationships=non_stale_rels,
        schema_fingerprint=schema_fp,
    )

    analyzer = SchemaAnalyzer(str(db_path))
    try:
        schema_profile = analyzer.analyze(existing_schema=schema, allowed_tables=allowed)
    finally:
        analyzer.close()

    return {
        "workspace": workspace,
        "database_path": db_path,
        "active_datasets": active_datasets,
        "active_tables": active_present_tables,
        "missing_tables": missing_tables,
        "unregistered_tables": unregistered_tables,
        "consistency_ok": len(missing_tables) == 0,
        "schema": schema,
        "schema_profile": schema_profile,
        "relationships": non_stale_rels,
        "relationship_graph": graph,
    }
