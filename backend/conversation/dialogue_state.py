from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import re
from typing import Any
from uuid import uuid4

from intelligence.query_ir import (
    ConditionLeaf,
    LogicalGroup,
    QueryIR,
)
from intelligence.semantic_linker import tokenize_identifier


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_sql_hash(sql: str | None) -> str:
    text = re.sub(r"\s+", " ", str(sql or "").strip())
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass
class ResultMetadata:
    row_count: int = 0
    columns: list[str] = field(default_factory=list)
    truncated: bool = False
    preview_rows: list[dict[str, Any]] = field(default_factory=list)
    execution_timestamp: str = ""
    sql_hash: str = ""
    query_revision: int = 0
    result_shape: str = "filtered_rows"  # full_table | filtered_rows | projected | grouped | aggregate | ranked

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ResultMetadata | None:
        if not isinstance(data, dict):
            return None
        return cls(
            row_count=int(data.get("row_count") or 0),
            columns=list(data.get("columns") or []),
            truncated=bool(data.get("truncated", False)),
            preview_rows=list((data.get("preview_rows") or [])[:5]),
            execution_timestamp=str(data.get("execution_timestamp") or ""),
            sql_hash=str(data.get("sql_hash") or ""),
            query_revision=int(data.get("query_revision") or 0),
            result_shape=str(data.get("result_shape") or "filtered_rows"),
        )


@dataclass
class PendingClarification:
    clarification_id: str
    clarification_type: str
    workspace_id: str
    original_question: str
    message: str
    relationship_id: str | None = None
    relationship: dict[str, Any] | None = None
    related_tables: list[str] = field(default_factory=list)
    candidates: list[Any] = field(default_factory=list)
    proposed_query_ir: dict[str, Any] | None = None
    schema_fingerprint: str = ""
    created_revision: int = 0
    status: str = "pending"  # pending | resolved | rejected | expired

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> PendingClarification | None:
        if not isinstance(data, dict) or not data.get("clarification_type"):
            return None
        return cls(
            clarification_id=str(data.get("clarification_id") or f"clar_{uuid4().hex[:10]}"),
            clarification_type=str(data["clarification_type"]),
            workspace_id=str(data.get("workspace_id") or "default"),
            original_question=str(data.get("original_question") or ""),
            message=str(data.get("message") or ""),
            relationship_id=data.get("relationship_id"),
            relationship=data.get("relationship"),
            related_tables=list(data.get("related_tables") or []),
            candidates=list(data.get("candidates") or []),
            proposed_query_ir=data.get("proposed_query_ir"),
            schema_fingerprint=str(data.get("schema_fingerprint") or ""),
            created_revision=int(data.get("created_revision") or 0),
            status=str(data.get("status") or "pending"),
        )


@dataclass
class QueryIRPatchOp:
    operation: str
    target: str = ""
    previous_value: Any = None
    new_value: Any = None
    reason: str = ""
    evidence: str = ""
    confidence: float = 1.0
    requires_confirmation: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DialogueState:
    """
    Canonical workspace-scoped dialogue state loaded from persistent storage.
    Uses QueryIR as the authoritative representation of current query state.
    """

    conversation_id: str
    workspace_id: str
    current_revision: int = 0
    status: str = "active"
    previous_messages: list[dict[str, Any]] = field(default_factory=list)
    last_successful_question: str = ""
    last_successful_query_ir: QueryIR | None = None
    last_successful_sql: str = ""
    last_result_metadata: ResultMetadata | None = None

    pending_clarification: PendingClarification | None = None

    schema_fingerprint: str = ""
    relationship_graph_fingerprint: str = ""
    active_dataset_ids: list[str] = field(default_factory=list)
    approved_relationship_ids: list[str] = field(default_factory=list)
    preferred_language: str | None = None
    last_detected_language: str = "en"

    @property
    def has_successful_query(self) -> bool:
        return bool(self.last_successful_query_ir is not None and self.last_successful_sql)

    @property
    def required_tables(self) -> list[str]:
        if self.last_successful_query_ir is None:
            return []
        return list(self.last_successful_query_ir.required_tables)

    def to_summary(self) -> dict[str, Any]:
        ir = self.last_successful_query_ir
        return {
            "conversation_id": self.conversation_id,
            "workspace_id": self.workspace_id,
            "current_revision": self.current_revision,
            "status": self.status,
            "has_successful_query": self.has_successful_query,
            "last_successful_question": self.last_successful_question,
            "last_successful_sql": self.last_successful_sql,
            "last_result_metadata": (
                self.last_result_metadata.to_dict()
                if self.last_result_metadata is not None
                else None
            ),
            "pending_clarification": (
                self.pending_clarification.to_dict()
                if self.pending_clarification is not None
                else None
            ),
            "schema_fingerprint": self.schema_fingerprint,
            "relationship_graph_fingerprint": self.relationship_graph_fingerprint,
            "active_dataset_ids": list(self.active_dataset_ids),
            "approved_relationship_ids": list(self.approved_relationship_ids),
            "preferred_language": self.preferred_language,
            "last_detected_language": self.last_detected_language,
            "current_query": {
                "tables": list(ir.required_tables) if ir else [],
                "intermediate_tables": list(ir.intermediate_tables) if ir else [],
                "projections": [p.to_dict() for p in ir.projection] if ir else [],
                "conditions": ir.where.to_dict() if (ir and ir.where) else None,
                "aggregations": [a.to_dict() for a in ir.aggregations] if ir else [],
                "group_by": [g.to_dict() for g in ir.group_by] if ir else [],
                "having": [h.to_dict() for h in ir.having] if ir else [],
                "order_by": [o.to_dict() for o in ir.order_by] if ir else [],
                "limit": ir.limit.to_dict() if (ir and ir.limit) else None,
                "approved_paths": list(ir.approved_paths) if ir else [],
                "intent": ir.primary_intent if ir else None,
            },
        }


class DialogueStateManager:
    """
    Loads, validates, resolves references for, and persists DialogueState
    through DatasetRegistry.
    """

    @staticmethod
    def from_registry_record(conversation_record: dict[str, Any]) -> DialogueState:
        state_row = conversation_record.get("state") or {}
        raw_ir = state_row.get("query_ir")
        ir = QueryIR.from_dict(raw_ir) if isinstance(raw_ir, dict) else None

        return DialogueState(
            conversation_id=str(conversation_record["conversation_id"]),
            workspace_id=str(conversation_record["workspace_id"]),
            current_revision=int(conversation_record.get("current_revision") or 0),
            status=str(conversation_record.get("status") or "active"),
            previous_messages=list(conversation_record.get("messages") or []),
            last_successful_question=str(state_row.get("last_successful_question") or ""),
            last_successful_query_ir=ir,
            last_successful_sql=str(state_row.get("last_successful_sql") or ""),
            last_result_metadata=ResultMetadata.from_dict(
                state_row.get("last_result_metadata")
            ),
            pending_clarification=PendingClarification.from_dict(
                state_row.get("pending_clarification")
            ),
            schema_fingerprint=str(
                state_row.get("schema_fingerprint")
                or conversation_record.get("schema_fingerprint")
                or ""
            ),
            relationship_graph_fingerprint=str(
                state_row.get("relationship_graph_fingerprint")
                or conversation_record.get("relationship_graph_fingerprint")
                or ""
            ),
            active_dataset_ids=list(state_row.get("active_dataset_ids") or []),
            approved_relationship_ids=list(state_row.get("approved_relationship_ids") or []),
            preferred_language=conversation_record.get("preferred_language"),
            last_detected_language=str(
                conversation_record.get("last_detected_language")
                or (conversation_record.get("messages") or [{}])[-1].get("source_language")
                or "en"
            ),
        )

    @staticmethod
    def infer_result_shape(
        ir: QueryIR | None,
        truncated: bool = False,
    ) -> str:
        if ir is None:
            return "full_table"
        if ir.limit is not None and ir.limit.is_top_n:
            return "ranked"
        if ir.group_by or ir.having:
            return "grouped"
        if ir.aggregations:
            return "aggregate"
        if ir.projection_explicit or ir.projection:
            return "projected"
        if ir.where is not None or ir.date_filters or ir.subqueries:
            return "filtered_rows"
        return "full_table"

    @staticmethod
    def build_result_metadata(
        processed_result: dict[str, Any] | None,
        execution_result: dict[str, Any] | None,
        generated_sql: str,
        ir: QueryIR | None,
        query_revision: int,
    ) -> ResultMetadata:
        res = processed_result or {}
        exec_res = execution_result or {}
        rows = res.get("rows") or exec_res.get("rows") or []
        cols = list(res.get("columns") or exec_res.get("columns") or [])
        truncated = bool(res.get("truncated") or exec_res.get("truncated", False))
        return ResultMetadata(
            row_count=int(res.get("row_count") or len(rows)),
            columns=cols,
            truncated=truncated,
            preview_rows=[dict(r) for r in rows[:5] if isinstance(r, dict)],
            execution_timestamp=_utc_now_iso(),
            sql_hash=compute_sql_hash(generated_sql),
            query_revision=query_revision,
            result_shape=DialogueStateManager.infer_result_shape(ir, truncated=truncated),
        )

    @staticmethod
    def _collect_ir_column_refs(ir: QueryIR) -> list[tuple[str, str]]:
        refs: list[tuple[str, str]] = []
        default_tbl = ir.required_tables[0] if len(ir.required_tables) == 1 else ""

        def _add(tbl: str, col: str) -> None:
            if col and col != "*":
                refs.append((tbl or default_tbl, col))

        for p in ir.projection:
            _add(p.table, p.column)
        for a in ir.aggregations:
            _add(a.table, a.column)
        for g in ir.group_by:
            _add(g.table, g.column)
        for h in ir.having:
            _add(h.table, h.column)
        for o in ir.order_by:
            _add(o.table, o.column)
        for d in ir.date_filters:
            _add(d.table, d.column)

        def _walk_cond(node: ConditionLeaf | LogicalGroup | None) -> None:
            if isinstance(node, LogicalGroup):
                for ch in node.conditions:
                    _walk_cond(ch)
            elif isinstance(node, ConditionLeaf):
                _add(node.table, node.column)

        _walk_cond(ir.where)
        return refs

    @staticmethod
    def validate_state_against_workspace(
        state: DialogueState,
        recovered: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Verify persisted DialogueState against current workspace schema,
        active datasets, and relationship registry before reusing any prior query context.
        """
        schema = recovered.get("schema") or {}
        live_fp = str(schema.get("_schema_fingerprint") or "")
        live_tables = {
            t: info
            for t, info in schema.items()
            if isinstance(t, str) and not t.startswith("_") and isinstance(info, dict)
        }
        active_datasets = recovered.get("active_datasets") or []
        live_ds_ids = {str(d.get("dataset_id")) for d in active_datasets if isinstance(d, dict)}
        live_ds_tables = {str(d.get("table_name")) for d in active_datasets if isinstance(d, dict)}

        reasons: list[str] = []

        # 1. Check pending clarification validity even if no prior query succeeded
        pending_valid = True
        pending_invalid_reason = ""
        if state.pending_clarification is not None and state.pending_clarification.status == "pending":
            pc = state.pending_clarification
            if pc.schema_fingerprint and live_fp and pc.schema_fingerprint != live_fp:
                pending_valid = False
                pending_invalid_reason = (
                    "The workspace schema changed while a clarification was pending."
                )
            elif pc.related_tables and any(t not in live_tables for t in pc.related_tables):
                pending_valid = False
                pending_invalid_reason = (
                    "A dataset/table referenced by the pending clarification is no longer available."
                )
            elif pc.relationship_id:
                graph = recovered.get("relationship_graph")
                if graph is not None:
                    rejected_ids = {
                        str(r.get("relationship_id"))
                        for r in (graph.rejected_edges or [])
                        if isinstance(r, dict)
                    }
                    stale_ids = {
                        str(r.get("relationship_id"))
                        for r in (graph.stale_edges or [])
                        if isinstance(r, dict)
                    }
                    if pc.relationship_id in rejected_ids:
                        pending_valid = False
                        pending_invalid_reason = f"Relationship '{pc.relationship_id}' was rejected."
                    elif pc.relationship_id in stale_ids:
                        pending_valid = False
                        pending_invalid_reason = f"Relationship '{pc.relationship_id}' became stale due to schema changes."

        if state.last_successful_query_ir is None:
            return {
                "valid": True,
                "state_stale": False,
                "reasons": [],
                "pending_valid": pending_valid,
                "pending_invalid_reason": pending_invalid_reason,
                "live_schema_fingerprint": live_fp,
            }

        ir = state.last_successful_query_ir

        # 2. Check active referenced tables exist (no silent fallback to another dataset)
        used_tables = list(dict.fromkeys(list(ir.required_tables) + list(ir.intermediate_tables)))
        for tbl in used_tables:
            if tbl not in live_tables:
                reasons.append(f"Referenced table '{tbl}' is missing or its dataset was removed.")
            elif active_datasets and tbl not in live_ds_tables:
                reasons.append(f"Dataset backing table '{tbl}' is no longer active.")

        # Check previously recorded active dataset IDs if none left for referenced tables
        if state.active_dataset_ids and live_ds_ids:
            removed_ds = [d for d in state.active_dataset_ids if d not in live_ds_ids]
            # If the table disappeared alongside dataset deletion, mark stale
            if removed_ds and any(t not in live_tables for t in used_tables):
                reasons.append("A dataset used in this conversation was deleted or deactivated.")

        # 3. Check all referenced columns still exist in those tables
        if not reasons:
            for tbl, col in DialogueStateManager._collect_ir_column_refs(ir):
                if tbl and tbl in live_tables:
                    cols = {
                        str(c.get("name")).casefold()
                        for c in (live_tables[tbl].get("columns") or [])
                        if isinstance(c, dict) and c.get("name")
                    }
                    if col.casefold() not in cols:
                        reasons.append(f"Referenced column '{tbl}.{col}' no longer exists in the workspace schema.")

        # 4. Check approved relationship IDs remain approved (not stale or rejected)
        graph = recovered.get("relationship_graph")
        if graph is not None:
            approved_ids = {
                str(r.get("relationship_id"))
                for r in (graph.approved_edges or [])
                if isinstance(r, dict) and r.get("relationship_id")
            }
            rejected_ids = {
                str(r.get("relationship_id"))
                for r in (graph.rejected_edges or [])
                if isinstance(r, dict) and r.get("relationship_id")
            }
            stale_ids = {
                str(r.get("relationship_id"))
                for r in (graph.stale_edges or [])
                if isinstance(r, dict) and r.get("relationship_id")
            }
            ir_rel_ids = list(state.approved_relationship_ids) + [
                str(p.get("relationship_id"))
                for p in (ir.approved_paths or [])
                if isinstance(p, dict) and p.get("relationship_id")
            ]
            for rid in dict.fromkeys(ir_rel_ids):
                if not rid:
                    continue
                if rid in rejected_ids:
                    reasons.append(f"Previously used relationship '{rid}' was rejected.")
                elif rid in stale_ids:
                    reasons.append(f"Previously used relationship '{rid}' became stale after a schema change.")
                elif rid not in approved_ids:
                    reasons.append(f"Previously used relationship '{rid}' is no longer approved.")

        # 5. Schema fingerprint drift where referenced table/schema changed structurally
        if (
            state.schema_fingerprint
            and live_fp
            and state.schema_fingerprint != live_fp
            and not reasons
            and len(ir.approved_paths or []) > 0
        ):
            # If a multi-table relationship fingerprint changed while schema drifted, re-check
            persisted_rels = schema.get("_persisted_relationships") or []
            if any(r.get("status") == "stale" for r in persisted_rels if isinstance(r, dict)):
                reasons.append("Workspace schema changed and one or more relationships require revalidation.")

        return {
            "valid": len(reasons) == 0,
            "state_stale": len(reasons) > 0,
            "reasons": list(dict.fromkeys(reasons)),
            "pending_valid": pending_valid,
            "pending_invalid_reason": pending_invalid_reason,
            "live_schema_fingerprint": live_fp,
        }

    @staticmethod
    def resolve_previous_result_reference(
        question: str,
        state: DialogueState,
    ) -> dict[str, Any]:
        """
        Resolve pronouns & result references ('them', 'those', 'these', 'it',
        'their names', 'those customers', 'the others', 'previous results', etc.)
        against the prior QueryIR and bounded ResultMetadata.
        """
        q = (question or "").strip()
        q_low = q.casefold()
        ir = state.last_successful_query_ir
        meta = state.last_result_metadata

        has_ref = bool(
            re.search(
                r"\b(them|they|their|those|these|it|its|previous|above|same|"
                r"the\s+others|that\s+group|this\s+group|previous\s+results?|prior\s+results?|"
                r"vallu|vaallu|vallani|vaallani|vallalo|vaallalo|vatini|vaatini|veerilo|virilo)\b",
                q_low,
            )
            or any(
                tok in q
                for tok in ("వాళ్ళ", "వాళ్ల", "వాటిని", "వీరిలో", "వారిలో", "వీటిలో", "వాటిలో", "మునుపటి", "ఇవే", "అవే")
            )
        )
        if not has_ref or ir is None:
            return {
                "has_reference": False,
                "reference_target": None,
                "prior_shape": meta.result_shape if meta else "none",
                "truncated_source": bool(meta and meta.truncated),
                "ambiguous": False,
                "ambiguity_reason": None,
            }

        prior_shape = meta.result_shape if meta else DialogueStateManager.infer_result_shape(ir)
        truncated = bool(meta and meta.truncated)

        # Detect genuinely ambiguous references:
        # 1. "the others" without clear single predicate polarity
        if re.search(r"\bthe\s+others\b", q_low):
            leaf_count = 0
            if ir.where:
                def _count_leaves(n: LogicalGroup | ConditionLeaf) -> int:
                    if isinstance(n, ConditionLeaf):
                        return 1
                    return sum(_count_leaves(c) for c in n.conditions)
                leaf_count = _count_leaves(ir.where)
            if leaf_count != 1:
                return {
                    "has_reference": True,
                    "reference_target": "complement",
                    "prior_shape": prior_shape,
                    "truncated_source": truncated,
                    "ambiguous": True,
                    "ambiguity_reason": (
                        "Cannot uniquely determine which condition to invert for 'the others'."
                    ),
                }

        # 2. Referring to prior rows with "them/those/their" after a scalar aggregate (single number)
        if prior_shape == "aggregate" and re.search(r"\b(?:them|those|their\s+names?|sort\s+them)\b", q_low):
            return {
                "has_reference": True,
                "reference_target": "aggregate_output",
                "prior_shape": prior_shape,
                "truncated_source": truncated,
                "ambiguous": True,
                "ambiguity_reason": (
                    "The previous query returned a single aggregate value rather than individual records. "
                    "Clarify whether to query the underlying records or start a new query."
                ),
            }

        # 3. Map target cleanly:
        # - ranked -> filtered_population unless user asks "only those top N"
        # - grouped -> grouped_results
        # - projected / filtered_rows / full_table -> filtered_population
        target = "filtered_population"
        if prior_shape == "grouped":
            target = "grouped_results"
        elif prior_shape == "ranked":
            target = "ranked_results"
        elif prior_shape == "projected":
            target = "projected_population"
        elif prior_shape == "full_table":
            target = "full_table"

        return {
            "has_reference": True,
            "reference_target": target,
            "prior_shape": prior_shape,
            "truncated_source": truncated,
            "referenced_tables": list(ir.required_tables),
            "referenced_columns": list(meta.columns) if meta else [p.column for p in ir.projection],
            "ambiguous": False,
            "ambiguity_reason": None,
        }

    @staticmethod
    def try_resolve_pending_clarification(
        user_message: str,
        pending: PendingClarification | None,
        active_schema: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Attempt to resolve an active persisted PendingClarification cleanly.

        Returns:
          action: "none" | "confirm_relationship" | "reject_relationship" |
                  "select_candidate" | "ignore_bare_yes"
        """
        if pending is None or pending.status != "pending":
            return {"action": "none"}

        msg = (user_message or "").strip()
        msg_low = msg.casefold()
        msg_tokens = set(tokenize_identifier(msg))

        # Rejection check
        reject_cue = bool(
            re.search(
                r"\b(no|nope|reject|decline|cancel|never|do\s+not|don't\s+join|not\s+related|wrong)\b",
                msg_low,
            )
        )
        confirm_word = bool(
            re.search(
                r"\b(confirm|confirmed|approve|approved|accept|accepted)\b",
                msg_low,
            )
        )
        yes_word = bool(
            re.search(
                r"\b(yes|yeah|yep|correct|right|ok|okay|sure|proceed)\b",
                msg_low,
            )
        )

        if pending.clarification_type == "relationship_confirmation":
            rel = pending.relationship or {}
            rel_id = str(pending.relationship_id or rel.get("relationship_id") or "").casefold()

            # Check if message specifies a DIFFERENT relationship_id explicitly
            mentioned_rel_ids = re.findall(r"\brel_[a-f0-9]+\b", msg_low)
            if mentioned_rel_ids and rel_id and rel_id not in mentioned_rel_ids:
                return {"action": "none"}

            rel_col_tokens: set[str] = set()
            for key in ("left_column", "right_column", "source_column", "target_column"):
                rel_col_tokens.update(tokenize_identifier(str(rel.get(key) or "")))
            mentions_rel_col = bool(rel_col_tokens and rel_col_tokens.intersection(msg_tokens))
            explicit_rel_phrase = bool(
                re.search(
                    r"\b(confirm\s+it|approve\s+it|confirm\s+this|approve\s+this|"
                    r"confirm\s+(?:the\s+)?relationship|approve\s+(?:the\s+)?relationship|"
                    r"same\s+entity|same\s+key|join\s+them|link\s+them|both\s+tables|"
                    r"refer\s+to\s+the\s+same)\b",
                    msg_low,
                )
            )
            if rel_id and rel_id in msg_low:
                if reject_cue:
                    return {"action": "reject_relationship", "relationship_id": pending.relationship_id}
                if confirm_word or yes_word:
                    return {"action": "confirm_relationship", "relationship_id": pending.relationship_id}

            if reject_cue and (explicit_rel_phrase or mentions_rel_col or len(msg_tokens) <= 5):
                return {"action": "reject_relationship", "relationship_id": pending.relationship_id}

            if (confirm_word or yes_word) and (explicit_rel_phrase or (mentions_rel_col and any(
                w in msg_low for w in ("same", "refer", "both", "join", "match", "connect", "link", "column", "relationship", "key")
            ))):
                return {"action": "confirm_relationship", "relationship_id": pending.relationship_id}

            # Bare "yes" / "yes, ..." without relationship target must NOT blindly approve!
            if msg_low in {"yes", "yeah", "yep", "ok", "okay", "sure"}:
                return {"action": "ignore_bare_yes"}

            return {"action": "none"}

        # Candidate-selection clarifications (column_disambiguation, aggregation_target, table_disambiguation, etc.)
        if pending.clarification_type in {
            "ambiguous_aggregation",
            "ambiguous_column",
            "column_disambiguation",
            "table_disambiguation",
            "ambiguous_date_column",
            "ambiguous_followup",
        }:
            matched_cands: list[Any] = []
            for cand in pending.candidates or []:
                c_str = str(cand if not isinstance(cand, dict) else (cand.get("column") or cand.get("table") or cand))
                c_low = c_str.casefold()
                if c_low in msg_low:
                    matched_cands.append(cand)
                else:
                    short = c_low.split(".")[-1]
                    if short and re.search(rf"\b{re.escape(short)}\b", msg_low):
                        matched_cands.append(cand)
            if len(matched_cands) == 1:
                return {
                    "action": "select_candidate",
                    "candidate": matched_cands[0],
                    "clarification_type": pending.clarification_type,
                }
            # Explicit follow-up / new-query confirmation for ambiguous_followup
            if pending.clarification_type == "ambiguous_followup":
                if re.search(r"\b(follow[\s-]*up|continue|previous|keep)\b", msg_low):
                    return {"action": "resolve_followup_choice", "choice": "follow_up"}
                if re.search(r"\b(new\s+question|new\s+query|independent|start\s+over|fresh)\b", msg_low):
                    return {"action": "resolve_followup_choice", "choice": "new_query"}

        return {"action": "none"}
