from __future__ import annotations

from collections import deque
import itertools
from typing import Any


class WorkspaceRelationshipGraph:
    """
    Workspace-scoped relationship graph for conservative multi-hop JOIN planning.

    Approved edges contain only declared foreign keys and explicitly user-confirmed
    relationships. Inferred suggestions and rejected edges are kept strictly
    separate so unconfirmed relationships never become automatic JOIN paths.
    """

    DEFAULT_MAX_HOPS = 4

    def __init__(
        self,
        workspace_id: str,
        tables: list[str] | set[str],
        relationships: list[dict[str, Any]] | None = None,
        schema_fingerprint: str = "",
    ):
        self.workspace_id = str(workspace_id or "default")
        self.nodes: list[str] = sorted(str(t) for t in tables)
        self._node_set: set[str] = set(self.nodes)
        self.schema_fingerprint = schema_fingerprint

        self.edges: dict[str, dict[str, Any]] = {}
        self.approved_edges: list[dict[str, Any]] = []
        self.suggested_edges: list[dict[str, Any]] = []
        self.rejected_edges: list[dict[str, Any]] = []
        self.stale_edges: list[dict[str, Any]] = []

        self._approved_adj: dict[str, list[dict[str, Any]]] = {t: [] for t in self.nodes}
        self._suggested_adj: dict[str, list[dict[str, Any]]] = {t: [] for t in self.nodes}

        for rel in relationships or []:
            self._add_edge(rel)

    @staticmethod
    def _edge_signature(rel: dict[str, Any]) -> tuple[str, tuple[str, ...], str, tuple[str, ...]]:
        src = str(rel.get("source_table") or rel.get("left_table") or "")
        tgt = str(rel.get("target_table") or rel.get("right_table") or "")
        s_cols = rel.get("source_columns") or [rel.get("source_column") or rel.get("left_column") or ""]
        t_cols = rel.get("target_columns") or [rel.get("target_column") or rel.get("right_column") or ""]
        s_tuple = tuple(str(c) for c in s_cols)
        t_tuple = tuple(str(c) for c in t_cols)
        # Canonical undirected endpoint signature to deduplicate duplicate specs
        if (src, s_tuple) <= (tgt, t_tuple):
            return (src, s_tuple, tgt, t_tuple)
        return (tgt, t_tuple, src, s_tuple)

    def _add_edge(self, rel: dict[str, Any]) -> None:
        if not isinstance(rel, dict):
            return
        rel_ws = rel.get("workspace_id")
        if rel_ws is not None and str(rel_ws) != self.workspace_id:
            # Strict cross-workspace edge prevention.
            return

        src = str(rel.get("source_table") or rel.get("left_table") or "")
        tgt = str(rel.get("target_table") or rel.get("right_table") or "")
        if src not in self._node_set or tgt not in self._node_set:
            return

        status = str(rel.get("status") or ("declared" if rel.get("verified") else "suggested")).lower()
        if rel.get("relationship_type") == "declared_foreign_key" and status not in {"rejected", "stale"}:
            status = "declared"

        rel_id = str(rel.get("relationship_id") or "")
        # Deduplicate identical relationship_id or identical table/column pairs while
        # preserving distinct multi-relationships between the same two tables.
        sig = self._edge_signature(rel)
        for existing in self.edges.values():
            if existing["relationship_id"] == rel_id or self._edge_signature(existing) == sig:
                # Declared / confirmed / rejected takes precedence over bare suggested
                priority = {"rejected": 4, "declared": 3, "confirmed": 2, "stale": 1, "suggested": 0}
                if priority.get(status, 0) > priority.get(existing["status"], 0):
                    self._remove_edge(existing["relationship_id"])
                    break
                return

        edge = dict(rel)
        edge["workspace_id"] = self.workspace_id
        edge["source_table"] = src
        edge["target_table"] = tgt
        edge["left_table"] = src
        edge["right_table"] = tgt
        edge["status"] = status
        edge["verified"] = status in {"declared", "confirmed"}
        if self.schema_fingerprint and not edge.get("schema_fingerprint"):
            edge["schema_fingerprint"] = self.schema_fingerprint

        self.edges[rel_id or f"anon_{len(self.edges)}"] = edge
        key = rel_id or f"anon_{len(self.edges) - 1}"
        edge["relationship_id"] = key

        if status in {"declared", "confirmed"}:
            self.approved_edges.append(edge)
            if src != tgt:
                self._approved_adj[src].append(edge)
                self._approved_adj[tgt].append(edge)
            else:
                self._approved_adj[src].append(edge)
        elif status == "rejected":
            self.rejected_edges.append(edge)
        elif status == "stale":
            self.stale_edges.append(edge)
        else:
            self.suggested_edges.append(edge)
            if src != tgt:
                self._suggested_adj[src].append(edge)
                self._suggested_adj[tgt].append(edge)
            else:
                self._suggested_adj[src].append(edge)

    def _remove_edge(self, rel_id: str) -> None:
        edge = self.edges.pop(rel_id, None)
        if not edge:
            return
        for bucket in (self.approved_edges, self.suggested_edges, self.rejected_edges, self.stale_edges):
            bucket[:] = [e for e in bucket if e["relationship_id"] != rel_id]
        for adj in (self._approved_adj, self._suggested_adj):
            for tbl in adj:
                adj[tbl] = [e for e in adj[tbl] if e["relationship_id"] != rel_id]

    def _shortest_simple_paths_pair(
        self,
        start: str,
        goal: str,
        adj: dict[str, list[dict[str, Any]]],
        max_hops: int,
    ) -> list[list[dict[str, Any]]]:
        """Find all shortest simple (acyclic) edge paths between two tables."""
        if start == goal:
            return [[]]
        queue: deque[tuple[str, list[dict[str, Any]], set[str]]] = deque([(start, [], {start})])
        found: list[list[dict[str, Any]]] = []
        best_len: int | None = None

        while queue:
            curr, path, visited = queue.popleft()
            if best_len is not None and len(path) >= best_len:
                continue
            if len(path) >= max_hops:
                continue

            for edge in adj.get(curr, []):
                src, tgt = edge["source_table"], edge["target_table"]
                if src == tgt:
                    # Skip self-referential edge for connecting distinct tables
                    continue
                nxt = tgt if curr == src else src
                if nxt in visited:
                    continue
                new_path = path + [edge]
                if nxt == goal:
                    if best_len is None or len(new_path) < best_len:
                        best_len = len(new_path)
                        found = [new_path]
                    elif len(new_path) == best_len:
                        found.append(new_path)
                else:
                    queue.append((nxt, new_path, visited | {nxt}))

        return found

    def _search_paths(
        self,
        required_tables: list[str],
        use_approved_only: bool,
        max_hops: int,
    ) -> dict[str, Any]:
        targets = list(dict.fromkeys(t for t in required_tables if t in self._node_set))
        if len(targets) <= 1:
            return {
                "connected": True,
                "paths": [[]],
                "ambiguous": False,
                "edge_count": 0,
            }

        if use_approved_only:
            adj = self._approved_adj
        else:
            adj = {
                t: self._approved_adj[t] + self._suggested_adj[t]
                for t in self.nodes
            }

        if len(targets) == 2:
            paths = self._shortest_simple_paths_pair(targets[0], targets[1], adj, max_hops=max_hops)
            if not paths:
                return {"connected": False, "paths": [], "ambiguous": False, "edge_count": 0}
            return {
                "connected": True,
                "paths": paths,
                "ambiguous": len(paths) > 1,
                "edge_count": len(paths[0]),
            }

        # Multi-terminal Steiner path search (k >= 3): grow connected acyclic edge sets
        # starting from targets[0] up to max_hops edges until all targets are covered.
        target_set = set(targets)
        queue: deque[tuple[frozenset[str], list[dict[str, Any]]]] = deque([(frozenset({targets[0]}), [])])
        solutions: list[list[dict[str, Any]]] = []
        best_edges: int | None = None
        seen_edge_sets: set[tuple[str, ...]] = set()
        seen_states: set[tuple[frozenset[str], tuple[str, ...]]] = set()

        while queue:
            covered_nodes, edges_used = queue.popleft()
            if best_edges is not None and len(edges_used) >= best_edges:
                continue
            if len(edges_used) >= max_hops:
                continue

            # Candidate edges expanding the current connected subtree to a new node
            next_edges: list[tuple[str, dict[str, Any]]] = []
            used_ids = {e["relationship_id"] for e in edges_used}
            for node in sorted(covered_nodes):
                for edge in adj.get(node, []):
                    eid = edge["relationship_id"]
                    if eid in used_ids:
                        continue
                    src, tgt = edge["source_table"], edge["target_table"]
                    if src == tgt:
                        continue
                    nxt = tgt if node == src else src
                    if nxt in covered_nodes:
                        continue
                    next_edges.append((nxt, edge))

            for nxt, edge in next_edges:
                new_nodes = covered_nodes | {nxt}
                new_edges = edges_used + [edge]
                sig = tuple(sorted(e["relationship_id"] for e in new_edges))
                state_key = (new_nodes, sig)
                if state_key in seen_states:
                    continue
                seen_states.add(state_key)

                if target_set.issubset(new_nodes):
                    if best_edges is None or len(new_edges) < best_edges:
                        best_edges = len(new_edges)
                        solutions = [new_edges]
                        seen_edge_sets = {sig}
                    elif len(new_edges) == best_edges and sig not in seen_edge_sets:
                        seen_edge_sets.add(sig)
                        solutions.append(new_edges)
                else:
                    queue.append((new_nodes, new_edges))

        if not solutions:
            return {"connected": False, "paths": [], "ambiguous": False, "edge_count": 0}

        return {
            "connected": True,
            "paths": solutions,
            "ambiguous": len(solutions) > 1,
            "edge_count": len(solutions[0]),
        }

    def find_join_paths(
        self,
        required_tables: list[str],
        max_hops: int = DEFAULT_MAX_HOPS,
    ) -> dict[str, Any]:
        """
        Plan conservative JOIN paths among ``required_tables``.

        1. First searches using ONLY approved edges (declared + confirmed).
        2. If not connected, checks whether adding unconfirmed suggested edges
           would connect the tables (so the API can request confirmation rather
           than inventing joins or failing silently).
        """
        approved = self._search_paths(required_tables, use_approved_only=True, max_hops=max_hops)
        if approved["connected"]:
            primary_path = approved["paths"][0]
            return {
                "status": "ambiguous" if approved["ambiguous"] else "approved",
                "approved_path": [] if approved["ambiguous"] else primary_path,
                "alternative_paths": approved["paths"] if approved["ambiguous"] else [],
                "suggested_path": [],
                "required_tables": list(dict.fromkeys(required_tables)),
                "intermediate_tables": self._intermediate_tables(required_tables, primary_path),
                "ambiguous": approved["ambiguous"],
                "needs_confirmation": False,
                "max_hops": max_hops,
            }

        suggested = self._search_paths(required_tables, use_approved_only=False, max_hops=max_hops)
        if suggested["connected"]:
            primary_sug = suggested["paths"][0]
            pending_suggestions = [
                e for e in primary_sug if e.get("status") == "suggested"
            ]
            return {
                "status": "needs_confirmation",
                "approved_path": [],
                "alternative_paths": suggested["paths"] if suggested["ambiguous"] else [],
                "suggested_path": primary_sug,
                "pending_suggestions": pending_suggestions,
                "required_tables": list(dict.fromkeys(required_tables)),
                "intermediate_tables": self._intermediate_tables(required_tables, primary_sug),
                "ambiguous": suggested["ambiguous"],
                "needs_confirmation": True,
                "max_hops": max_hops,
            }

        return {
            "status": "disconnected",
            "approved_path": [],
            "alternative_paths": [],
            "suggested_path": [],
            "pending_suggestions": [],
            "required_tables": list(dict.fromkeys(required_tables)),
            "intermediate_tables": [],
            "ambiguous": False,
            "needs_confirmation": False,
            "max_hops": max_hops,
        }

    @staticmethod
    def _intermediate_tables(
        required_tables: list[str],
        edges: list[dict[str, Any]],
    ) -> list[str]:
        req = set(required_tables)
        inter: list[str] = []
        for e in edges:
            for tbl in (e.get("source_table"), e.get("target_table")):
                if tbl and tbl not in req and tbl not in inter:
                    inter.append(tbl)
        return inter

    def to_summary(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "schema_fingerprint": self.schema_fingerprint,
            "nodes": self.nodes,
            "approved_count": len(self.approved_edges),
            "suggested_count": len(self.suggested_edges),
            "rejected_count": len(self.rejected_edges),
            "stale_count": len(self.stale_edges),
            "approved_edges": self.approved_edges,
            "suggested_edges": self.suggested_edges,
            "rejected_edges": self.rejected_edges,
            "stale_edges": self.stale_edges,
        }
