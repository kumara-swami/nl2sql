from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.pool import NullPool

from database import database_manager
from .paths import (
    validate_conversation_id,
    validate_workspace_database_path,
    validate_workspace_id,
)


class WorkspaceNotFoundError(LookupError):
    """Raised when a requested workspace ID does not exist."""


class DatasetNotFoundError(LookupError):
    """Raised when a requested dataset ID does not exist."""


class CrossWorkspaceAccessError(PermissionError):
    """Raised when attempting to access a dataset belonging to a different workspace."""


class WorkspaceRecoveryError(RuntimeError):
    """Raised when persistent workspace database or table integrity check fails."""


class RelationshipNotFoundError(LookupError):
    """Raised when a requested relationship ID does not exist."""


class StaleRelationshipError(RuntimeError):
    """Raised when attempting to use or confirm a stale relationship."""


class ConversationNotFoundError(LookupError):
    """Raised when a requested conversation ID does not exist."""


class ConversationConflictError(RuntimeError):
    """Raised when a concurrent or stale-revision conversation update conflicts."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class DatasetRegistry:
    """
    Persistent SQLite/SQLAlchemy metadata registry for workspaces and uploaded datasets.

    Stored separately from user-uploaded table data (``registry.db``) so
    workspace/dataset metadata never pollutes queryable dataset schemas.
    """

    DEFAULT_WORKSPACE_ID = "default"
    DEFAULT_WORKSPACE_NAME = "Default Workspace"

    def __init__(self, registry_path: str | Path | None = None):
        self._explicit_registry_path = Path(registry_path) if registry_path is not None else None
        self._metadata = MetaData()
        self._workspaces = Table(
            "workspaces",
            self._metadata,
            Column("workspace_id", String(64), primary_key=True),
            Column("name", String(255), nullable=False),
            Column("database_path", Text, nullable=False),
            Column("created_at", String(64), nullable=False),
            Column("updated_at", String(64), nullable=False),
            Column("status", String(32), nullable=False, default="active"),
        )
        self._datasets = Table(
            "datasets",
            self._metadata,
            Column("dataset_id", String(64), primary_key=True),
            Column(
                "workspace_id",
                String(64),
                ForeignKey("workspaces.workspace_id"),
                nullable=False,
            ),
            Column("original_filename", Text, nullable=False),
            Column("stored_filename", Text, nullable=False),
            Column("stored_path", Text, nullable=False),
            Column("file_format", String(32), nullable=False),
            Column("table_name", String(255), nullable=False),
            Column("row_count", Integer, nullable=False),
            Column("column_count", Integer, nullable=False),
            Column("selected_sheet", Text, nullable=True),
            Column("available_sheets_json", Text, nullable=True),
            Column("column_mapping_json", Text, nullable=True),
            Column("profile_json", Text, nullable=True),
            Column("uploaded_at", String(64), nullable=False),
            Column("status", String(32), nullable=False, default="active"),
            Column("deleted_at", String(64), nullable=True),
        )
        self._relationships = Table(
            "relationships",
            self._metadata,
            Column("relationship_id", String(64), primary_key=True),
            Column(
                "workspace_id",
                String(64),
                ForeignKey("workspaces.workspace_id"),
                nullable=False,
            ),
            Column("source_table", String(255), nullable=False),
            Column("source_column", Text, nullable=False),
            Column("target_table", String(255), nullable=False),
            Column("target_column", Text, nullable=False),
            Column("relationship_type", String(64), nullable=False),
            Column("cardinality", String(32), nullable=True),
            Column("status", String(32), nullable=False, default="suggested"),
            Column("confidence_score", Float, nullable=True),
            Column("evidence_json", Text, nullable=True),
            Column("schema_fingerprint", String(64), nullable=False, default=""),
            Column("source_table_fingerprint", String(64), nullable=True),
            Column("target_table_fingerprint", String(64), nullable=True),
            Column("confirmed_at", String(64), nullable=True),
            Column("rejected_at", String(64), nullable=True),
            Column("updated_at", String(64), nullable=False),
        )
        self._conversations = Table(
            "conversations",
            self._metadata,
            Column("conversation_id", String(64), primary_key=True),
            Column(
                "workspace_id",
                String(64),
                ForeignKey("workspaces.workspace_id"),
                nullable=False,
            ),
            Column("title", Text, nullable=False),
            Column("created_at", String(64), nullable=False),
            Column("updated_at", String(64), nullable=False),
            Column("last_activity_at", String(64), nullable=False),
            Column("status", String(32), nullable=False, default="active"),
            Column("current_revision", Integer, nullable=False, default=0),
            Column("schema_fingerprint", String(64), nullable=False, default=""),
            Column("relationship_graph_fingerprint", String(64), nullable=False, default=""),
            Column("preferred_language", String(32), nullable=True),
            Column("last_detected_language", String(32), nullable=False, default="en"),
        )
        self._conversation_messages = Table(
            "conversation_messages",
            self._metadata,
            Column("message_id", String(64), primary_key=True),
            Column(
                "conversation_id",
                String(64),
                ForeignKey("conversations.conversation_id", ondelete="CASCADE"),
                nullable=False,
            ),
            Column(
                "workspace_id",
                String(64),
                ForeignKey("workspaces.workspace_id"),
                nullable=False,
            ),
            Column("sequence_number", Integer, nullable=False),
            Column("role", String(32), nullable=False),
            Column("original_message", Text, nullable=False),
            Column("normalized_message", Text, nullable=True),
            Column("source_language", String(32), nullable=False, default="en"),
            Column("timestamp", String(64), nullable=False),
            Column("query_revision", Integer, nullable=False, default=0),
            Column("processing_status", String(32), nullable=False, default="completed"),
            Column("clarification_status", String(64), nullable=True),
            Column("generated_sql", Text, nullable=True),
            Column("result_metadata_json", Text, nullable=True),
            Column("error_info_json", Text, nullable=True),
            Column("idempotency_key", String(128), nullable=True),
            UniqueConstraint("conversation_id", "sequence_number", name="uq_conversation_seq"),
        )
        self._conversation_states = Table(
            "conversation_states",
            self._metadata,
            Column(
                "conversation_id",
                String(64),
                ForeignKey("conversations.conversation_id", ondelete="CASCADE"),
                primary_key=True,
            ),
            Column(
                "workspace_id",
                String(64),
                ForeignKey("workspaces.workspace_id"),
                nullable=False,
            ),
            Column("query_revision", Integer, nullable=False, default=0),
            Column("query_ir_json", Text, nullable=True),
            Column("query_plan_json", Text, nullable=True),
            Column("last_successful_sql", Text, nullable=True),
            Column("last_successful_question", Text, nullable=True),
            Column("selected_tables_json", Text, nullable=True),
            Column("approved_relationship_ids_json", Text, nullable=True),
            Column("filters_json", Text, nullable=True),
            Column("projections_json", Text, nullable=True),
            Column("aggregation_json", Text, nullable=True),
            Column("grouping_json", Text, nullable=True),
            Column("ordering_json", Text, nullable=True),
            Column("limiting_json", Text, nullable=True),
            Column("pending_clarification_json", Text, nullable=True),
            Column("last_result_metadata_json", Text, nullable=True),
            Column("active_dataset_ids_json", Text, nullable=True),
            Column("schema_fingerprint", String(64), nullable=False, default=""),
            Column("relationship_graph_fingerprint", String(64), nullable=False, default=""),
            Column("updated_at", String(64), nullable=False),
        )

    @property
    def registry_path(self) -> Path:
        if self._explicit_registry_path is not None:
            return self._explicit_registry_path.resolve()
        return (Path(database_manager.DATABASE_DIRECTORY) / "registry.db").resolve()

    @property
    def workspaces_dir(self) -> Path:
        return (self.registry_path.parent / "workspaces").resolve()

    def _get_engine(self):
        reg_path = self.registry_path
        reg_path.parent.mkdir(parents=True, exist_ok=True)
        return create_engine(
            f"sqlite:///{reg_path}",
            poolclass=NullPool,
            connect_args={"timeout": 15.0},
        )

    def initialize(self) -> None:
        """Create registry tables additively without touching existing data."""
        engine = self._get_engine()
        try:
            self._metadata.create_all(engine)
            # Additive, idempotent column migrations for existing Phase 6 registries
            with engine.begin() as conn:
                conv_cols = {
                    row[1]
                    for row in conn.exec_driver_sql("PRAGMA table_info(conversations)").fetchall()
                }
                if "preferred_language" not in conv_cols:
                    conn.exec_driver_sql(
                        "ALTER TABLE conversations ADD COLUMN preferred_language VARCHAR(32)"
                    )
                if "last_detected_language" not in conv_cols:
                    conn.exec_driver_sql(
                        "ALTER TABLE conversations ADD COLUMN last_detected_language VARCHAR(32) NOT NULL DEFAULT 'en'"
                    )
                msg_cols = {
                    row[1]
                    for row in conn.exec_driver_sql("PRAGMA table_info(conversation_messages)").fetchall()
                }
                if "source_language" not in msg_cols:
                    conn.exec_driver_sql(
                        "ALTER TABLE conversation_messages ADD COLUMN source_language VARCHAR(32) NOT NULL DEFAULT 'en'"
                    )
        finally:
            engine.dispose()

    def ensure_default_workspace(self) -> dict[str, Any]:
        """
        Ensure the default/legacy workspace exists and preserve any pre-existing
        tables in ``nl_to_sql.db`` on first initialization.
        """
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                existing = conn.execute(
                    select(self._workspaces).where(
                        self._workspaces.c.workspace_id == self.DEFAULT_WORKSPACE_ID
                    )
                ).mappings().first()

            if existing is not None:
                return dict(existing)

            default_db_path = Path(database_manager.DATABASE_PATH).resolve()
            database_manager.ensure_sqlite_database_file(default_db_path)

            now = _utc_now_iso()
            with engine.begin() as conn:
                conn.execute(
                    self._workspaces.insert().values(
                        workspace_id=self.DEFAULT_WORKSPACE_ID,
                        name=self.DEFAULT_WORKSPACE_NAME,
                        database_path=str(default_db_path),
                        created_at=now,
                        updated_at=now,
                        status="active",
                    )
                )

            # Bootstrap any pre-existing user tables in nl_to_sql.db non-destructively
            # so legacy assets remain discoverable without overwriting or altering them.
            self._bootstrap_legacy_tables(default_db_path)

            with engine.connect() as conn:
                created = conn.execute(
                    select(self._workspaces).where(
                        self._workspaces.c.workspace_id == self.DEFAULT_WORKSPACE_ID
                    )
                ).mappings().first()
                return dict(created)
        finally:
            engine.dispose()

    def _bootstrap_legacy_tables(self, db_path: Path) -> None:
        if not db_path.exists():
            return
        with database_manager.database_engine_scope(db_path) as db_engine:
            inspector = inspect(db_engine)
            tables = [
                t for t in inspector.get_table_names()
                if not str(t).startswith("sqlite_")
            ]
            if not tables:
                return
            preparer = db_engine.dialect.identifier_preparer
            with db_engine.connect() as conn:
                for tbl in tables:
                    cols = inspector.get_columns(tbl)
                    q_tbl = preparer.quote(tbl)
                    row_count = int(conn.execute(text(f"SELECT COUNT(*) FROM {q_tbl}")).scalar_one())
                    mapping = [
                        {
                            "index": i,
                            "original_name": c["name"],
                            "sql_name": c["name"],
                            "normalized_name": str(c["name"]).strip().casefold(),
                            "was_renamed": False,
                            "rename_reason": None,
                        }
                        for i, c in enumerate(cols)
                    ]
                    self.register_dataset(
                        workspace_id=self.DEFAULT_WORKSPACE_ID,
                        original_filename=f"{tbl} (existing table)",
                        stored_filename="",
                        stored_path="",
                        file_format="sqlite_legacy",
                        table_name=tbl,
                        row_count=row_count,
                        column_count=len(cols),
                        selected_sheet=None,
                        available_sheets=[],
                        column_mapping=mapping,
                        profile={"source": "legacy_sqlite_bootstrap"},
                    )

    def create_workspace(
        self,
        name: str,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        self.initialize()
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Workspace name cannot be empty.")

        ws_id = validate_workspace_id(
            workspace_id if workspace_id is not None else f"ws_{uuid4().hex[:10]}"
        )
        db_path = validate_workspace_database_path(
            self.workspaces_dir / f"{ws_id}.db",
            allowed_roots=[self.workspaces_dir],
            allowed_exact_paths=[],
            must_exist=False,
        )
        database_manager.ensure_sqlite_database_file(db_path)

        now = _utc_now_iso()
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                existing = conn.execute(
                    select(self._workspaces).where(
                        self._workspaces.c.workspace_id == ws_id
                    )
                ).first()
                if existing is not None:
                    raise ValueError(f"Workspace '{ws_id}' already exists.")

                conn.execute(
                    self._workspaces.insert().values(
                        workspace_id=ws_id,
                        name=clean_name,
                        database_path=str(db_path),
                        created_at=now,
                        updated_at=now,
                        status="active",
                    )
                )
            return self.get_workspace(ws_id)
        finally:
            engine.dispose()

    def get_workspace(self, workspace_id: str) -> dict[str, Any]:
        try:
            clean_ws = validate_workspace_id(workspace_id)
        except ValueError as exc:
            raise WorkspaceNotFoundError(f"Invalid or unknown workspace '{workspace_id}'.") from exc
        self.initialize()
        if clean_ws == self.DEFAULT_WORKSPACE_ID:
            return self.ensure_default_workspace()

        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    select(self._workspaces).where(
                        self._workspaces.c.workspace_id == clean_ws
                    )
                ).mappings().first()
            if row is None:
                raise WorkspaceNotFoundError(f"Workspace '{clean_ws}' not found.")
            return dict(row)
        finally:
            engine.dispose()

    def list_workspaces(self) -> list[dict[str, Any]]:
        self.ensure_default_workspace()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                ws_rows = conn.execute(
                    select(self._workspaces).order_by(self._workspaces.c.created_at)
                ).mappings().all()
                ds_rows = conn.execute(
                    select(self._datasets.c.workspace_id, self._datasets.c.status)
                ).mappings().all()

            counts: dict[str, int] = {}
            for ds in ds_rows:
                if ds["status"] == "active":
                    counts[ds["workspace_id"]] = counts.get(ds["workspace_id"], 0) + 1

            result = []
            for ws in ws_rows:
                item = dict(ws)
                item["active_dataset_count"] = counts.get(ws["workspace_id"], 0)
                result.append(item)
            return result
        finally:
            engine.dispose()

    @staticmethod
    def _deserialize_dataset(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["available_sheets"] = json.loads(item.pop("available_sheets_json") or "[]")
        item["column_mapping"] = json.loads(item.pop("column_mapping_json") or "[]")
        item["profile"] = json.loads(item.pop("profile_json") or "{}")
        return item

    def register_dataset(
        self,
        workspace_id: str,
        original_filename: str,
        stored_filename: str,
        stored_path: str,
        file_format: str,
        table_name: str,
        row_count: int,
        column_count: int,
        selected_sheet: str | None = None,
        available_sheets: list[str] | None = None,
        column_mapping: list[dict[str, Any]] | None = None,
        profile: dict[str, Any] | None = None,
        dataset_id: str | None = None,
    ) -> dict[str, Any]:
        self.get_workspace(workspace_id)
        ds_id = dataset_id or f"ds_{uuid4().hex[:12]}"
        now = _utc_now_iso()

        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conn.execute(
                    self._datasets.insert().values(
                        dataset_id=ds_id,
                        workspace_id=workspace_id,
                        original_filename=original_filename,
                        stored_filename=stored_filename,
                        stored_path=stored_path,
                        file_format=file_format,
                        table_name=table_name,
                        row_count=int(row_count),
                        column_count=int(column_count),
                        selected_sheet=selected_sheet,
                        available_sheets_json=json.dumps(available_sheets or []),
                        column_mapping_json=json.dumps(column_mapping or []),
                        profile_json=json.dumps(profile or {}, default=str),
                        uploaded_at=now,
                        status="active",
                        deleted_at=None,
                    )
                )
            return self.get_dataset(ds_id, workspace_id=workspace_id)
        finally:
            engine.dispose()

    def list_datasets(
        self,
        workspace_id: str | None = None,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        self.ensure_default_workspace()
        if workspace_id is not None:
            self.get_workspace(workspace_id)

        engine = self._get_engine()
        try:
            stmt = select(self._datasets).order_by(self._datasets.c.uploaded_at)
            if workspace_id is not None:
                stmt = stmt.where(self._datasets.c.workspace_id == workspace_id)
            if not include_deleted:
                stmt = stmt.where(self._datasets.c.status == "active")

            with engine.connect() as conn:
                rows = conn.execute(stmt).mappings().all()
            return [self._deserialize_dataset(r) for r in rows]
        finally:
            engine.dispose()

    def get_dataset(
        self,
        dataset_id: str,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    select(self._datasets).where(
                        self._datasets.c.dataset_id == dataset_id
                    )
                ).mappings().first()

            if row is None:
                raise DatasetNotFoundError(f"Dataset '{dataset_id}' not found.")

            dataset = self._deserialize_dataset(row)
            if workspace_id is not None and dataset["workspace_id"] != workspace_id:
                raise CrossWorkspaceAccessError(
                    f"Dataset '{dataset_id}' does not belong to workspace '{workspace_id}'."
                )
            return dataset
        finally:
            engine.dispose()

    def get_all_registered_table_names(self, workspace_id: str) -> set[str]:
        datasets = self.list_datasets(workspace_id=workspace_id, include_deleted=True)
        return {d["table_name"] for d in datasets}

    def get_active_table_names(self, workspace_id: str) -> list[str]:
        datasets = self.list_datasets(workspace_id=workspace_id, include_deleted=False)
        return [d["table_name"] for d in datasets]

    def soft_delete_dataset(
        self,
        dataset_id: str,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        dataset = self.get_dataset(dataset_id, workspace_id=workspace_id)
        if dataset["status"] == "deleted":
            return dataset

        now = _utc_now_iso()
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conn.execute(
                    self._datasets.update()
                    .where(self._datasets.c.dataset_id == dataset_id)
                    .values(status="deleted", deleted_at=now)
                )
            return self.get_dataset(dataset_id, workspace_id=workspace_id)
        finally:
            engine.dispose()

    def restore_dataset(
        self,
        dataset_id: str,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        dataset = self.get_dataset(dataset_id, workspace_id=workspace_id)
        if dataset["status"] == "active":
            return dataset

        workspace = self.get_workspace(dataset["workspace_id"])
        db_path = Path(workspace["database_path"])
        if not db_path.exists():
            raise WorkspaceRecoveryError(
                f"Cannot restore dataset '{dataset_id}': workspace database file is missing."
            )

        with database_manager.database_engine_scope(db_path) as db_engine:
            physical_tables = set(inspect(db_engine).get_table_names())
        if dataset["table_name"] not in physical_tables:
            raise WorkspaceRecoveryError(
                f"Cannot restore dataset '{dataset_id}': physical table '{dataset['table_name']}' is missing."
            )

        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conn.execute(
                    self._datasets.update()
                    .where(self._datasets.c.dataset_id == dataset_id)
                    .values(status="active", deleted_at=None)
                )
            return self.get_dataset(dataset_id, workspace_id=workspace_id)
        finally:
            engine.dispose()

    # ==============================================================
    # PERSISTENT RELATIONSHIP REGISTRY (PHASE 3)
    # ==============================================================

    @staticmethod
    def _deserialize_relationship(row: Any) -> dict[str, Any]:
        item = dict(row)
        payload = json.loads(item.pop("evidence_json") or "{}")
        if isinstance(payload, dict):
            item["evidence"] = payload.get("evidence", [])
            item["score_breakdown"] = payload.get("score_breakdown", {})
            item["source_columns"] = payload.get("source_columns", [item["source_column"]])
            item["target_columns"] = payload.get("target_columns", [item["target_column"]])
            item["is_composite"] = bool(payload.get("is_composite", False))
            item["is_self_referential"] = bool(payload.get("is_self_referential", False))
            item["exact_overlap_ratio"] = payload.get("exact_overlap_ratio")
            item["normalized_overlap_ratio"] = payload.get("normalized_overlap_ratio")
            item["case_mismatch_only"] = bool(payload.get("case_mismatch_only", False))
            item["requires_transformation_review"] = bool(
                payload.get("requires_transformation_review", False)
            )
            item["confidence_level"] = payload.get("confidence_level")
        else:
            item["evidence"] = []
            item["score_breakdown"] = {}
            item["source_columns"] = [item["source_column"]]
            item["target_columns"] = [item["target_column"]]
        item["left_table"] = item["source_table"]
        item["left_column"] = item["source_column"]
        item["right_table"] = item["target_table"]
        item["right_column"] = item["target_column"]
        item["verified"] = item["status"] in {"declared", "confirmed"}
        item["confidence"] = (
            "declared" if item["status"] == "declared" else item.get("confidence_level")
        )
        return item

    def sync_discovered_relationships(
        self,
        workspace_id: str,
        discovered_relationships: list[dict[str, Any]],
        table_fingerprints: dict[str, str],
        schema_fingerprint: str = "",
    ) -> list[dict[str, Any]]:
        """
        Persist newly discovered relationships and invalidate stale decisions
        when participating tables or columns change.
        """
        self.get_workspace(workspace_id)
        now = _utc_now_iso()
        active_set = set(table_fingerprints.keys())
        discovered_by_id = {
            str(r["relationship_id"]): r
            for r in discovered_relationships
            if isinstance(r, dict) and r.get("relationship_id")
        }

        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                existing_rows = conn.execute(
                    select(self._relationships).where(
                        self._relationships.c.workspace_id == workspace_id
                    )
                ).mappings().all()
                existing_by_id = {r["relationship_id"]: dict(r) for r in existing_rows}

                # 1. Detect stale persisted relationships when tables vanish or fingerprints change.
                for rel_id, ex in existing_by_id.items():
                    s_tbl = ex["source_table"]
                    t_tbl = ex["target_table"]
                    cur_s_fp = table_fingerprints.get(s_tbl)
                    cur_t_fp = table_fingerprints.get(t_tbl)
                    tables_present = s_tbl in active_set and t_tbl in active_set
                    fps_match = (
                        cur_s_fp == ex.get("source_table_fingerprint")
                        and cur_t_fp == ex.get("target_table_fingerprint")
                    )
                    disc = discovered_by_id.get(rel_id)
                    still_discovered = disc is not None

                    # Active declared FKs verified directly against SQLite DDL stay declared
                    # unless their FK constraint was removed or participating tables vanished.
                    is_active_declared_fk = (
                        ex.get("relationship_type") == "declared_foreign_key"
                        and tables_present
                        and still_discovered
                        and disc.get("relationship_type") == "declared_foreign_key"
                    )
                    if is_active_declared_fk:
                        continue

                    if not tables_present or not fps_match or not still_discovered:
                        if ex["status"] != "stale":
                            conn.execute(
                                self._relationships.update()
                                .where(self._relationships.c.relationship_id == rel_id)
                                .values(status="stale", updated_at=now)
                            )

                # 2. Upsert current declared and suggested discoveries without
                #    overwriting valid confirmed/rejected decisions.
                for rel_id, rel in discovered_by_id.items():
                    s_tbl = rel["source_table"]
                    t_tbl = rel["target_table"]
                    s_fp = table_fingerprints.get(s_tbl, "")
                    t_fp = table_fingerprints.get(t_tbl, "")
                    payload = json.dumps(
                        {
                            "evidence": rel.get("evidence", []),
                            "score_breakdown": rel.get("score_breakdown", {}),
                            "source_columns": rel.get("source_columns", [rel["source_column"]]),
                            "target_columns": rel.get("target_columns", [rel["target_column"]]),
                            "is_composite": bool(rel.get("is_composite", False)),
                            "is_self_referential": bool(rel.get("is_self_referential", False)),
                            "exact_overlap_ratio": rel.get("exact_overlap_ratio"),
                            "normalized_overlap_ratio": rel.get("normalized_overlap_ratio"),
                            "case_mismatch_only": bool(rel.get("case_mismatch_only", False)),
                            "requires_transformation_review": bool(
                                rel.get("requires_transformation_review", False)
                            ),
                            "confidence_level": rel.get("confidence_level"),
                        },
                        default=str,
                    )

                    ex = existing_by_id.get(rel_id)
                    if ex is None:
                        init_status = (
                            "declared"
                            if rel.get("relationship_type") == "declared_foreign_key"
                            else "suggested"
                        )
                        conn.execute(
                            self._relationships.insert().values(
                                relationship_id=rel_id,
                                workspace_id=workspace_id,
                                source_table=s_tbl,
                                source_column=str(rel["source_column"]),
                                target_table=t_tbl,
                                target_column=str(rel["target_column"]),
                                relationship_type=str(rel.get("relationship_type", "inferred_candidate")),
                                cardinality=rel.get("cardinality"),
                                status=init_status,
                                confidence_score=float(rel.get("confidence_score") or 0.0),
                                evidence_json=payload,
                                schema_fingerprint=schema_fingerprint,
                                source_table_fingerprint=s_fp,
                                target_table_fingerprint=t_fp,
                                confirmed_at=now if init_status == "declared" else None,
                                rejected_at=None,
                                updated_at=now,
                            )
                        )
                    else:
                        fps_match = (
                            s_fp == ex.get("source_table_fingerprint")
                            and t_fp == ex.get("target_table_fingerprint")
                        )
                        is_declared_fk = rel.get("relationship_type") == "declared_foreign_key"
                        was_declared_fk = ex.get("relationship_type") == "declared_foreign_key"
                        # Preserve confirmed/rejected when underlying tables did not change;
                        # declared FKs present in SQLite DDL never degrade into inferred suggestions.
                        next_status = ex["status"]
                        if was_declared_fk and not is_declared_fk:
                            next_status = "stale"
                        elif is_declared_fk:
                            if ex["status"] != "rejected":
                                next_status = "declared"
                        elif not fps_match:
                            # Schema changed -> confirmed/rejected decisions become stale and
                            # must not be silently reused against the modified schema.
                            if ex["status"] in {"confirmed", "rejected", "stale"}:
                                next_status = "stale"
                            else:
                                next_status = "suggested"

                        conn.execute(
                            self._relationships.update()
                            .where(self._relationships.c.relationship_id == rel_id)
                            .values(
                                relationship_type=str(rel.get("relationship_type", ex["relationship_type"])),
                                cardinality=rel.get("cardinality"),
                                status=next_status,
                                confidence_score=float(rel.get("confidence_score") or 0.0),
                                evidence_json=payload,
                                schema_fingerprint=schema_fingerprint,
                                source_table_fingerprint=s_fp,
                                target_table_fingerprint=t_fp,
                                confirmed_at=None if next_status == "suggested" else ex.get("confirmed_at"),
                                rejected_at=None if next_status == "suggested" else ex.get("rejected_at"),
                                updated_at=now,
                            )
                        )
        finally:
            engine.dispose()

        return self.list_relationships(workspace_id, include_stale=True)

    def list_relationships(
        self,
        workspace_id: str,
        include_stale: bool = False,
    ) -> list[dict[str, Any]]:
        self.get_workspace(workspace_id)
        engine = self._get_engine()
        try:
            stmt = select(self._relationships).where(
                self._relationships.c.workspace_id == workspace_id
            )
            if not include_stale:
                stmt = stmt.where(self._relationships.c.status != "stale")
            with engine.connect() as conn:
                rows = conn.execute(stmt).mappings().all()
            return [self._deserialize_relationship(r) for r in rows]
        finally:
            engine.dispose()

    def get_relationship(
        self,
        relationship_id: str,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    select(self._relationships).where(
                        self._relationships.c.relationship_id == relationship_id
                    )
                ).mappings().first()
            if row is None:
                raise RelationshipNotFoundError(
                    f"Relationship '{relationship_id}' not found."
                )
            rel = self._deserialize_relationship(row)
            if workspace_id is not None and rel["workspace_id"] != workspace_id:
                raise CrossWorkspaceAccessError(
                    f"Relationship '{relationship_id}' does not belong to workspace '{workspace_id}'."
                )
            return rel
        finally:
            engine.dispose()

    def confirm_relationship(
        self,
        workspace_id: str,
        relationship_id: str,
        active_schema: dict[str, Any] | None = None,
        allow_stale_reconfirm: bool = False,
    ) -> dict[str, Any]:
        self.get_workspace(workspace_id)
        rel = self.get_relationship(relationship_id, workspace_id=workspace_id)
        if rel["status"] == "stale":
            if not allow_stale_reconfirm:
                raise StaleRelationshipError(
                    f"Relationship '{relationship_id}' is stale because its schema or dataset changed."
                )
            if active_schema is None:
                raise StaleRelationshipError(
                    f"Reconfirming stale relationship '{relationship_id}' requires current schema verification."
                )
            discovered_ids = active_schema.get("_all_discovered_ids")
            if isinstance(discovered_ids, (set, list, tuple)) and relationship_id not in set(discovered_ids):
                raise StaleRelationshipError(
                    f"Stale relationship '{relationship_id}' is no longer valid in the current schema."
                )

        if active_schema is not None:
            s_tbl = rel["source_table"]
            t_tbl = rel["target_table"]
            if s_tbl not in active_schema or t_tbl not in active_schema:
                raise StaleRelationshipError(
                    f"Referenced table(s) for '{relationship_id}' no longer exist in workspace '{workspace_id}'."
                )
            s_cols_present = {
                str(c.get("name"))
                for c in (active_schema[s_tbl].get("columns") or [])
                if isinstance(c, dict)
            }
            t_cols_present = {
                str(c.get("name"))
                for c in (active_schema[t_tbl].get("columns") or [])
                if isinstance(c, dict)
            }
            if not set(rel.get("source_columns") or [rel["source_column"]]).issubset(s_cols_present) or not set(
                rel.get("target_columns") or [rel["target_column"]]
            ).issubset(t_cols_present):
                raise StaleRelationshipError(
                    f"Referenced column(s) for '{relationship_id}' no longer exist."
                )

            cur_s_fp = active_schema[s_tbl].get("schema_fingerprint")
            cur_t_fp = active_schema[t_tbl].get("schema_fingerprint")
            if (
                rel.get("source_table_fingerprint")
                and cur_s_fp
                and cur_s_fp != rel.get("source_table_fingerprint")
            ) or (
                rel.get("target_table_fingerprint")
                and cur_t_fp
                and cur_t_fp != rel.get("target_table_fingerprint")
            ):
                raise StaleRelationshipError(
                    f"Underlying dataset schema changed; relationship '{relationship_id}' must be re-evaluated."
                )

        if rel["status"] in {"confirmed", "declared"}:
            return rel

        now = _utc_now_iso()
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conn.execute(
                    self._relationships.update()
                    .where(self._relationships.c.relationship_id == relationship_id)
                    .values(status="confirmed", confirmed_at=now, rejected_at=None, updated_at=now)
                )
            return self.get_relationship(relationship_id, workspace_id=workspace_id)
        finally:
            engine.dispose()

    def reject_relationship(
        self,
        workspace_id: str,
        relationship_id: str,
    ) -> dict[str, Any]:
        self.get_workspace(workspace_id)
        rel = self.get_relationship(relationship_id, workspace_id=workspace_id)
        if rel["status"] == "rejected":
            return rel
        now = _utc_now_iso()
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conn.execute(
                    self._relationships.update()
                    .where(self._relationships.c.relationship_id == relationship_id)
                    .values(status="rejected", rejected_at=now, confirmed_at=None, updated_at=now)
                )
            return self.get_relationship(relationship_id, workspace_id=workspace_id)
        finally:
            engine.dispose()

    # ==============================================================
    # PERSISTENT CONVERSATION STORAGE (PHASE 6)
    # ==============================================================

    @staticmethod
    def _json_loads(raw: str | None, default: Any) -> Any:
        if not raw:
            return default
        try:
            return json.loads(raw)
        except Exception:
            return default

    @classmethod
    def _deserialize_message(cls, row: Any) -> dict[str, Any]:
        item = dict(row)
        item["result_metadata"] = cls._json_loads(item.pop("result_metadata_json", None), None)
        item["error_info"] = cls._json_loads(item.pop("error_info_json", None), None)
        return item

    @classmethod
    def _deserialize_conversation_state(cls, row: Any | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        item["query_ir"] = cls._json_loads(item.pop("query_ir_json", None), None)
        item["query_plan"] = cls._json_loads(item.pop("query_plan_json", None), None)
        item["selected_tables"] = cls._json_loads(item.pop("selected_tables_json", None), [])
        item["approved_relationship_ids"] = cls._json_loads(
            item.pop("approved_relationship_ids_json", None), []
        )
        item["filters"] = cls._json_loads(item.pop("filters_json", None), None)
        item["projections"] = cls._json_loads(item.pop("projections_json", None), [])
        item["aggregation"] = cls._json_loads(item.pop("aggregation_json", None), None)
        item["grouping"] = cls._json_loads(item.pop("grouping_json", None), None)
        item["ordering"] = cls._json_loads(item.pop("ordering_json", None), [])
        item["limiting"] = cls._json_loads(item.pop("limiting_json", None), None)
        item["pending_clarification"] = cls._json_loads(
            item.pop("pending_clarification_json", None), None
        )
        item["last_result_metadata"] = cls._json_loads(
            item.pop("last_result_metadata_json", None), None
        )
        item["active_dataset_ids"] = cls._json_loads(
            item.pop("active_dataset_ids_json", None), []
        )
        return item

    def create_conversation(
        self,
        workspace_id: str,
        title: str | None = None,
        conversation_id: str | None = None,
        schema_fingerprint: str = "",
        relationship_graph_fingerprint: str = "",
        active_dataset_ids: list[str] | None = None,
        preferred_language: str | None = None,
    ) -> dict[str, Any]:
        self.get_workspace(workspace_id)
        conv_id = (
            validate_conversation_id(conversation_id)
            if conversation_id is not None
            else f"conv_{uuid4().hex[:12]}"
        )
        clean_title = str(title or "").strip() or "New Conversation"
        now = _utc_now_iso()

        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                existing = conn.execute(
                    select(self._conversations).where(
                        self._conversations.c.conversation_id == conv_id
                    )
                ).first()
                if existing is not None:
                    raise ConversationConflictError(
                        f"Conversation '{conv_id}' already exists."
                    )
                conn.execute(
                    self._conversations.insert().values(
                        conversation_id=conv_id,
                        workspace_id=workspace_id,
                        title=clean_title[:200],
                        created_at=now,
                        updated_at=now,
                        last_activity_at=now,
                        status="active",
                        current_revision=0,
                        schema_fingerprint=str(schema_fingerprint or ""),
                        relationship_graph_fingerprint=str(relationship_graph_fingerprint or ""),
                        preferred_language=(str(preferred_language).strip() if preferred_language else None),
                        last_detected_language=str(preferred_language or "en"),
                    )
                )
                conn.execute(
                    self._conversation_states.insert().values(
                        conversation_id=conv_id,
                        workspace_id=workspace_id,
                        query_revision=0,
                        query_ir_json=None,
                        query_plan_json=None,
                        last_successful_sql=None,
                        last_successful_question=None,
                        selected_tables_json=json.dumps([]),
                        approved_relationship_ids_json=json.dumps([]),
                        filters_json=None,
                        projections_json=json.dumps([]),
                        aggregation_json=None,
                        grouping_json=None,
                        ordering_json=json.dumps([]),
                        limiting_json=None,
                        pending_clarification_json=None,
                        last_result_metadata_json=None,
                        active_dataset_ids_json=json.dumps(list(active_dataset_ids or [])),
                        schema_fingerprint=str(schema_fingerprint or ""),
                        relationship_graph_fingerprint=str(relationship_graph_fingerprint or ""),
                        updated_at=now,
                    )
                )
            return self.get_conversation(conv_id, workspace_id=workspace_id)
        finally:
            engine.dispose()

    def list_conversations(
        self,
        workspace_id: str,
        limit: int = 50,
        offset: int = 0,
        include_archived: bool = False,
    ) -> dict[str, Any]:
        self.get_workspace(workspace_id)
        safe_limit = max(1, min(int(limit), 200))
        safe_offset = max(0, int(offset))

        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                base_stmt = select(self._conversations).where(
                    self._conversations.c.workspace_id == workspace_id
                )
                if not include_archived:
                    base_stmt = base_stmt.where(self._conversations.c.status != "archived")

                total = int(
                    conn.execute(
                        select(func.count()).select_from(base_stmt.subquery())
                    ).scalar_one()
                )
                rows = conn.execute(
                    base_stmt.order_by(
                        self._conversations.c.last_activity_at.desc(),
                        self._conversations.c.created_at.desc(),
                    )
                    .limit(safe_limit)
                    .offset(safe_offset)
                ).mappings().all()

                items: list[dict[str, Any]] = []
                for r in rows:
                    item = dict(r)
                    msg_count = int(
                        conn.execute(
                            select(func.count())
                            .select_from(self._conversation_messages)
                            .where(
                                self._conversation_messages.c.conversation_id == item["conversation_id"]
                            )
                        ).scalar_one()
                    )
                    item["message_count"] = msg_count
                    items.append(item)
            return {
                "conversations": items,
                "total": total,
                "limit": safe_limit,
                "offset": safe_offset,
            }
        finally:
            engine.dispose()

    def get_conversation(
        self,
        conversation_id: str,
        workspace_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        try:
            clean_cid = validate_conversation_id(conversation_id)
        except ValueError as exc:
            raise ConversationNotFoundError(f"Conversation '{conversation_id}' not found.") from exc

        self.initialize()
        if workspace_id is not None:
            self.get_workspace(workspace_id)

        safe_limit = max(1, min(int(limit), 500))
        safe_offset = max(0, int(offset))

        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                conv_row = conn.execute(
                    select(self._conversations).where(
                        self._conversations.c.conversation_id == clean_cid
                    )
                ).mappings().first()
                if conv_row is None:
                    raise ConversationNotFoundError(f"Conversation '{clean_cid}' not found.")

                conv = dict(conv_row)
                if workspace_id is not None and conv["workspace_id"] != workspace_id:
                    raise CrossWorkspaceAccessError(
                        f"Conversation '{clean_cid}' does not belong to workspace '{workspace_id}'."
                    )

                total_messages = int(
                    conn.execute(
                        select(func.count())
                        .select_from(self._conversation_messages)
                        .where(self._conversation_messages.c.conversation_id == clean_cid)
                    ).scalar_one()
                )
                msg_rows = conn.execute(
                    select(self._conversation_messages)
                    .where(self._conversation_messages.c.conversation_id == clean_cid)
                    .order_by(self._conversation_messages.c.sequence_number.asc())
                    .limit(safe_limit)
                    .offset(safe_offset)
                ).mappings().all()

                state_row = conn.execute(
                    select(self._conversation_states).where(
                        self._conversation_states.c.conversation_id == clean_cid
                    )
                ).mappings().first()

            conv["messages"] = [self._deserialize_message(m) for m in msg_rows]
            conv["total_messages"] = total_messages
            conv["limit"] = safe_limit
            conv["offset"] = safe_offset
            conv["state"] = self._deserialize_conversation_state(state_row)
            return conv
        finally:
            engine.dispose()

    def get_conversation_state(
        self,
        conversation_id: str,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        conv = self.get_conversation(
            conversation_id,
            workspace_id=workspace_id,
            limit=1,
            offset=0,
        )
        return {
            "conversation": {
                k: v for k, v in conv.items() if k not in {"messages", "state"}
            },
            "state": conv.get("state") or {},
        }

    def check_conversation_idempotency(
        self,
        conversation_id: str,
        workspace_id: str,
        idempotency_key: str | None,
    ) -> dict[str, Any] | None:
        if not idempotency_key or not str(idempotency_key).strip():
            return None
        key = str(idempotency_key).strip()
        conv = self.get_conversation(conversation_id, workspace_id=workspace_id, limit=500, offset=0)
        for msg in reversed(conv.get("messages") or []):
            if msg.get("role") == "assistant" and msg.get("idempotency_key") == key:
                return msg
        return None

    def record_conversation_turn(
        self,
        conversation_id: str,
        workspace_id: str,
        user_message: str,
        normalized_message: str,
        assistant_message: str,
        processing_status: str = "completed",
        clarification_status: str | None = None,
        generated_sql: str | None = None,
        query_ir: dict[str, Any] | None = None,
        query_plan: dict[str, Any] | None = None,
        last_successful_sql: str | None = None,
        last_successful_question: str | None = None,
        selected_tables: list[str] | None = None,
        approved_relationship_ids: list[str] | None = None,
        pending_clarification: dict[str, Any] | None = None,
        clear_pending_clarification: bool = False,
        result_metadata: dict[str, Any] | None = None,
        active_dataset_ids: list[str] | None = None,
        schema_fingerprint: str = "",
        relationship_graph_fingerprint: str = "",
        error_info: dict[str, Any] | None = None,
        expected_revision: int | None = None,
        update_query_state: bool = True,
        idempotency_key: str | None = None,
        conversation_status: str = "active",
        source_language: str = "en",
        preferred_language: str | None = None,
    ) -> dict[str, Any]:
        """
        Atomically append (user, assistant) messages and update dialogue state
        with optimistic revision verification and unique sequence numbering.
        """
        try:
            clean_cid = validate_conversation_id(conversation_id)
        except ValueError as exc:
            raise ConversationNotFoundError(f"Conversation '{conversation_id}' not found.") from exc

        self.get_workspace(workspace_id)
        now = _utc_now_iso()
        user_msg_id = f"msg_{uuid4().hex[:12]}"
        asst_msg_id = f"msg_{uuid4().hex[:12]}"

        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conv_row = conn.execute(
                    select(self._conversations).where(
                        self._conversations.c.conversation_id == clean_cid
                    )
                ).mappings().first()
                if conv_row is None:
                    raise ConversationNotFoundError(f"Conversation '{clean_cid}' not found.")
                if conv_row["workspace_id"] != workspace_id:
                    raise CrossWorkspaceAccessError(
                        f"Conversation '{clean_cid}' does not belong to workspace '{workspace_id}'."
                    )

                current_rev = int(conv_row["current_revision"])
                if expected_revision is not None and int(expected_revision) != current_rev:
                    raise ConversationConflictError(
                        f"Conversation revision conflict: expected {expected_revision}, current is {current_rev}."
                    )

                next_rev = current_rev + 1
                title_val = conv_row["title"]
                if title_val == "New Conversation" and user_message.strip():
                    title_val = user_message.strip()[:80]

                upd_conv = conn.execute(
                    self._conversations.update()
                    .where(
                        self._conversations.c.conversation_id == clean_cid,
                        self._conversations.c.current_revision == current_rev,
                    )
                    .values(
                        title=title_val,
                        updated_at=now,
                        last_activity_at=now,
                        status=conversation_status,
                        current_revision=next_rev,
                        schema_fingerprint=str(schema_fingerprint or conv_row["schema_fingerprint"] or ""),
                        relationship_graph_fingerprint=str(
                            relationship_graph_fingerprint
                            or conv_row["relationship_graph_fingerprint"]
                            or ""
                        ),
                        last_detected_language=str(source_language or "en"),
                        preferred_language=(
                            str(preferred_language).strip()
                            if preferred_language
                            else conv_row.get("preferred_language")
                        ),
                    )
                )
                if upd_conv.rowcount != 1:
                    raise ConversationConflictError(
                        "Concurrent conversation update detected; retry with latest revision."
                    )

                max_seq = conn.execute(
                    select(func.max(self._conversation_messages.c.sequence_number)).where(
                        self._conversation_messages.c.conversation_id == clean_cid
                    )
                ).scalar_one()
                base_seq = int(max_seq or 0)

                conn.execute(
                    self._conversation_messages.insert().values(
                        message_id=user_msg_id,
                        conversation_id=clean_cid,
                        workspace_id=workspace_id,
                        sequence_number=base_seq + 1,
                        role="user",
                        original_message=user_message,
                        normalized_message=normalized_message,
                        source_language=str(source_language or "en"),
                        timestamp=now,
                        query_revision=next_rev,
                        processing_status=processing_status,
                        clarification_status=clarification_status,
                        generated_sql=None,
                        result_metadata_json=None,
                        error_info_json=None,
                        idempotency_key=idempotency_key,
                    )
                )
                conn.execute(
                    self._conversation_messages.insert().values(
                        message_id=asst_msg_id,
                        conversation_id=clean_cid,
                        workspace_id=workspace_id,
                        sequence_number=base_seq + 2,
                        role="assistant",
                        original_message=assistant_message,
                        normalized_message=None,
                        timestamp=now,
                        query_revision=next_rev,
                        processing_status=processing_status,
                        clarification_status=clarification_status,
                        generated_sql=generated_sql,
                        result_metadata_json=(
                            json.dumps(result_metadata, default=str)
                            if result_metadata is not None
                            else None
                        ),
                        error_info_json=(
                            json.dumps(error_info, default=str)
                            if error_info is not None
                            else None
                        ),
                        idempotency_key=idempotency_key,
                    )
                )

                state_row = conn.execute(
                    select(self._conversation_states).where(
                        self._conversation_states.c.conversation_id == clean_cid
                    )
                ).mappings().first()

                state_values: dict[str, Any] = {
                    "updated_at": now,
                    "schema_fingerprint": str(schema_fingerprint or ""),
                    "relationship_graph_fingerprint": str(relationship_graph_fingerprint or ""),
                }
                if active_dataset_ids is not None:
                    state_values["active_dataset_ids_json"] = json.dumps(list(active_dataset_ids))
                if clear_pending_clarification:
                    state_values["pending_clarification_json"] = None
                elif pending_clarification is not None:
                    state_values["pending_clarification_json"] = json.dumps(
                        pending_clarification, default=str
                    )

                if update_query_state and query_ir is not None:
                    ir_tbls = (query_ir.get("tables") or {}) if isinstance(query_ir, dict) else {}
                    ir_agg = (query_ir.get("aggregation") or {}) if isinstance(query_ir, dict) else {}
                    ir_grp = (query_ir.get("grouping") or {}) if isinstance(query_ir, dict) else {}
                    ir_proj = (query_ir.get("projection") or {}) if isinstance(query_ir, dict) else {}
                    state_values.update({
                        "query_revision": next_rev,
                        "query_ir_json": json.dumps(query_ir, default=str),
                        "query_plan_json": (
                            json.dumps(query_plan, default=str)
                            if query_plan is not None
                            else None
                        ),
                        "last_successful_sql": last_successful_sql or generated_sql,
                        "last_successful_question": last_successful_question or user_message,
                        "selected_tables_json": json.dumps(
                            list(selected_tables if selected_tables is not None else (ir_tbls.get("required_tables") or []))
                        ),
                        "approved_relationship_ids_json": json.dumps(list(approved_relationship_ids or [])),
                        "filters_json": json.dumps(query_ir.get("conditions"), default=str),
                        "projections_json": json.dumps(ir_proj, default=str),
                        "aggregation_json": json.dumps(ir_agg, default=str),
                        "grouping_json": json.dumps(ir_grp, default=str),
                        "ordering_json": json.dumps(query_ir.get("ordering") or [], default=str),
                        "limiting_json": json.dumps(query_ir.get("limiting"), default=str),
                        "last_result_metadata_json": (
                            json.dumps(result_metadata, default=str)
                            if result_metadata is not None
                            else None
                        ),
                    })

                if state_row is None:
                    state_values.setdefault("conversation_id", clean_cid)
                    state_values.setdefault("workspace_id", workspace_id)
                    state_values.setdefault("query_revision", next_rev if update_query_state else 0)
                    conn.execute(self._conversation_states.insert().values(**state_values))
                else:
                    conn.execute(
                        self._conversation_states.update()
                        .where(self._conversation_states.c.conversation_id == clean_cid)
                        .values(**state_values)
                    )

            updated = self.get_conversation(clean_cid, workspace_id=workspace_id, limit=500)
            updated["last_user_message_id"] = user_msg_id
            updated["last_assistant_message_id"] = asst_msg_id
            return updated
        finally:
            engine.dispose()

    def update_conversation_status(
        self,
        conversation_id: str,
        workspace_id: str,
        status: str,
        clear_pending: bool = False,
        schema_fingerprint: str | None = None,
        relationship_graph_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        conv = self.get_conversation(conversation_id, workspace_id=workspace_id, limit=1)
        clean_cid = conv["conversation_id"]
        now = _utc_now_iso()
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conv_upd: dict[str, Any] = {"status": status, "updated_at": now}
                if schema_fingerprint is not None:
                    conv_upd["schema_fingerprint"] = schema_fingerprint
                if relationship_graph_fingerprint is not None:
                    conv_upd["relationship_graph_fingerprint"] = relationship_graph_fingerprint
                conn.execute(
                    self._conversations.update()
                    .where(self._conversations.c.conversation_id == clean_cid)
                    .values(**conv_upd)
                )
                if clear_pending:
                    conn.execute(
                        self._conversation_states.update()
                        .where(self._conversation_states.c.conversation_id == clean_cid)
                        .values(pending_clarification_json=None, updated_at=now)
                    )
            return self.get_conversation(clean_cid, workspace_id=workspace_id, limit=100)
        finally:
            engine.dispose()

    def reset_conversation_state(
        self,
        conversation_id: str,
        workspace_id: str,
        schema_fingerprint: str = "",
        relationship_graph_fingerprint: str = "",
        active_dataset_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        conv = self.get_conversation(conversation_id, workspace_id=workspace_id, limit=1)
        clean_cid = conv["conversation_id"]
        now = _utc_now_iso()
        reset_msg_id = f"msg_{uuid4().hex[:12]}"

        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                next_rev = int(conv["current_revision"]) + 1
                conn.execute(
                    self._conversations.update()
                    .where(self._conversations.c.conversation_id == clean_cid)
                    .values(
                        status="active",
                        current_revision=next_rev,
                        updated_at=now,
                        last_activity_at=now,
                        schema_fingerprint=str(schema_fingerprint or ""),
                        relationship_graph_fingerprint=str(relationship_graph_fingerprint or ""),
                    )
                )
                max_seq = conn.execute(
                    select(func.max(self._conversation_messages.c.sequence_number)).where(
                        self._conversation_messages.c.conversation_id == clean_cid
                    )
                ).scalar_one()
                conn.execute(
                    self._conversation_messages.insert().values(
                        message_id=reset_msg_id,
                        conversation_id=clean_cid,
                        workspace_id=workspace_id,
                        sequence_number=int(max_seq or 0) + 1,
                        role="system",
                        original_message="Query context reset.",
                        normalized_message="reset",
                        timestamp=now,
                        query_revision=next_rev,
                        processing_status="reset",
                        clarification_status=None,
                        generated_sql=None,
                        result_metadata_json=None,
                        error_info_json=None,
                    )
                )
                conn.execute(
                    self._conversation_states.update()
                    .where(self._conversation_states.c.conversation_id == clean_cid)
                    .values(
                        query_revision=next_rev,
                        query_ir_json=None,
                        query_plan_json=None,
                        last_successful_sql=None,
                        last_successful_question=None,
                        selected_tables_json=json.dumps([]),
                        approved_relationship_ids_json=json.dumps([]),
                        filters_json=None,
                        projections_json=json.dumps([]),
                        aggregation_json=None,
                        grouping_json=None,
                        ordering_json=json.dumps([]),
                        limiting_json=None,
                        pending_clarification_json=None,
                        last_result_metadata_json=None,
                        active_dataset_ids_json=json.dumps(list(active_dataset_ids or [])),
                        schema_fingerprint=str(schema_fingerprint or ""),
                        relationship_graph_fingerprint=str(relationship_graph_fingerprint or ""),
                        updated_at=now,
                    )
                )
            return self.get_conversation(clean_cid, workspace_id=workspace_id, limit=200)
        finally:
            engine.dispose()

    def delete_conversation(
        self,
        conversation_id: str,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        conv = self.get_conversation(conversation_id, workspace_id=workspace_id, limit=1)
        clean_cid = conv["conversation_id"]
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conn.execute(
                    self._conversation_messages.delete().where(
                        self._conversation_messages.c.conversation_id == clean_cid
                    )
                )
                conn.execute(
                    self._conversation_states.delete().where(
                        self._conversation_states.c.conversation_id == clean_cid
                    )
                )
                conn.execute(
                    self._conversations.delete().where(
                        self._conversations.c.conversation_id == clean_cid
                    )
                )
            return {
                "conversation_id": clean_cid,
                "workspace_id": conv["workspace_id"],
                "deleted": True,
            }
        finally:
            engine.dispose()
