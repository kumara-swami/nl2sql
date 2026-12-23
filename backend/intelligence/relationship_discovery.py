from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from sqlalchemy import text

from .semantic_linker import (
    _CANONICAL_SYNONYM,
    are_types_compatible,
    canonical_tokens,
    classify_type_affinity,
    tokenize_identifier,
)


def make_relationship_id(
    workspace_id: str,
    source_table: str,
    source_columns: list[str] | str,
    target_table: str,
    target_columns: list[str] | str,
) -> str:
    """Create a deterministic, workspace-scoped relationship identifier."""
    src_cols = [source_columns] if isinstance(source_columns, str) else list(source_columns)
    tgt_cols = [target_columns] if isinstance(target_columns, str) else list(target_columns)
    payload = "|".join([
        str(workspace_id or "default"),
        str(source_table),
        ",".join(str(c) for c in src_cols),
        str(target_table),
        ",".join(str(c) for c in tgt_cols),
    ])
    return f"rel_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:12]}"


class RelationshipDiscoveryEngine:
    """
    Explainable, dataset-independent relationship discovery engine.

    Supports:
      - Declared foreign keys (single and composite, highest trust).
      - Multi-evidence inferred relationship suggestions combining name/token
        similarity, type affinity, exact vs case-folded overlap, referenced
        uniqueness, cardinality consistency, and NULL proportion.

    All inferred relationships are strictly suggestions (``verified=False``)
    until explicitly confirmed by the user.
    """

    DEFAULT_SAMPLE_LIMIT = 5000
    DEFAULT_MIN_CONFIDENCE = 0.50
    DEFAULT_HIGH_THRESHOLD = 0.75
    DEFAULT_MEDIUM_THRESHOLD = 0.50
    DEFAULT_MIN_UNIQUENESS_RATIO = 0.95
    DEFAULT_MIN_EXACT_OVERLAP = 0.50
    DEFAULT_MIN_SAMPLE_COUNT = 2

    # Heuristic confidence formula weights (sum = 1.00)
    WEIGHTS: dict[str, float] = {
        "name_similarity": 0.20,
        "type_compatibility": 0.10,
        "exact_overlap": 0.35,
        "referenced_uniqueness": 0.20,
        "cardinality_consistency": 0.10,
        "null_health": 0.05,
    }

    def __init__(
        self,
        engine: Any,
        workspace_id: str = "default",
        sample_limit: int = DEFAULT_SAMPLE_LIMIT,
        high_threshold: float = DEFAULT_HIGH_THRESHOLD,
        medium_threshold: float = DEFAULT_MEDIUM_THRESHOLD,
        min_exact_overlap: float = DEFAULT_MIN_EXACT_OVERLAP,
    ):
        self.engine = engine
        self.workspace_id = str(workspace_id or "default")
        self.sample_limit = max(50, int(sample_limit))
        self.high_threshold = float(high_threshold)
        self.medium_threshold = float(medium_threshold)
        self.min_exact_overlap = float(min_exact_overlap)

    def _quote(self, identifier: str) -> str:
        return self.engine.dialect.identifier_preparer.quote(identifier)

    @staticmethod
    def _join_col_str(cols: list[str] | str) -> str:
        if isinstance(cols, str):
            return cols
        return ", ".join(str(c) for c in cols)

    @staticmethod
    def _norm_ident(name: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", str(name).strip().casefold())

    def compute_name_similarity(
        self,
        left_table: str,
        left_col: str,
        right_table: str,
        right_col: str,
    ) -> tuple[float, list[str]]:
        """Score identifier similarity [0.0, 1.0] across spaces, CamelCase, prefixes, and synonyms."""
        l_norm = self._norm_ident(left_col)
        r_norm = self._norm_ident(right_col)
        if not l_norm or not r_norm:
            return 0.0, []

        l_toks = tokenize_identifier(left_col)
        r_toks = tokenize_identifier(right_col)
        l_canon = set(canonical_tokens(l_toks))
        r_canon = set(canonical_tokens(r_toks))
        lt_canon = set(canonical_tokens(tokenize_identifier(left_table)))
        rt_canon = set(canonical_tokens(tokenize_identifier(right_table)))

        reasons: list[str] = []
        if l_norm == r_norm:
            id_key = _CANONICAL_SYNONYM.get("id")
            # Pure generic "id" vs "id" has weaker name evidence unless table context matches.
            if set(l_canon) == {id_key}:
                reasons.append("Generic identifier name match ('id').")
                return 0.45, reasons
            reasons.append(f"Exact normalized column name match ('{left_col}' vs '{right_col}').")
            return 1.0, reasons

        # Prefix pattern: order_customer_id <-> customer_id, or customer_id <-> customers.id
        if l_toks and r_toks:
            l_with_tbl = set(canonical_tokens(tokenize_identifier(left_table) + l_toks))
            r_with_tbl = set(canonical_tokens(tokenize_identifier(right_table) + r_toks))
            id_key = _CANONICAL_SYNONYM.get("id")
            if id_key in l_canon and id_key in r_canon:
                # e.g. customers.id <-> orders.customer_id
                if l_canon == {id_key} and lt_canon.intersection(r_canon):
                    reasons.append(f"Referenced PK '{left_table}.{left_col}' matches entity-prefixed FK '{right_col}'.")
                    return 0.90, reasons
                if r_canon == {id_key} and rt_canon.intersection(l_canon):
                    reasons.append(f"Referenced PK '{right_table}.{right_col}' matches entity-prefixed FK '{left_col}'.")
                    return 0.90, reasons
                # e.g. client_id <-> customer_id
                if l_canon == r_canon:
                    reasons.append(f"Synonym-equivalent identifier names ('{left_col}' <-> '{right_col}').")
                    return 0.85, reasons
                # e.g. order_customer_id <-> customer_id
                l_ent = l_canon - {id_key} - lt_canon
                r_ent = r_canon - {id_key} - rt_canon
                if l_ent and r_ent and (l_ent.issubset(r_canon) or r_ent.issubset(l_canon) or l_ent.intersection(r_ent)):
                    reasons.append(f"Shared entity identifier token(s) between '{left_col}' and '{right_col}'.")
                    return 0.78, reasons

            if l_with_tbl == r_with_tbl:
                reasons.append("Table-prefixed identifier equivalence.")
                return 0.72, reasons

        # General Jaccard over canonical tokens (ignore pure id-only overlap unless meaningful tokens overlap)
        inter = l_canon.intersection(r_canon)
        id_key = _CANONICAL_SYNONYM.get("id")
        non_id_inter = {t for t in inter if t != id_key}
        if not non_id_inter:
            return 0.0, []
        union = l_canon | r_canon
        jacc = len(inter) / len(union)
        if jacc >= 0.45:
            reasons.append(f"Shared semantic column tokens: {sorted(non_id_inter)}.")
            return round(min(0.75, 0.35 + 0.5 * jacc), 4), reasons
        return 0.0, []

    def _fetch_bounded_values(self, table_name: str, column_name: str) -> dict[str, Any]:
        """Collect bounded column values and SQL NULL statistics without full-table copies."""
        qt = self._quote(table_name)
        qc = self._quote(column_name)
        with self.engine.connect() as conn:
            total_rows, non_null_rows, distinct_exact = conn.execute(
                text(f"SELECT COUNT(*), COUNT({qc}), COUNT(DISTINCT {qc}) FROM {qt}")
            ).one()
            rows = conn.execute(
                text(
                    f"SELECT {qc} FROM {qt} WHERE {qc} IS NOT NULL LIMIT :lim"
                ),
                {"lim": self.sample_limit},
            ).fetchall()

        values = [r[0] for r in rows if r[0] is not None]
        exact_set: set[Any] = set()
        norm_set: set[str] = set()
        for v in values:
            exact_set.add(v)
            s = str(v).strip().casefold()
            if s:
                norm_set.add(s)

        total_int = int(total_rows or 0)
        non_null_int = int(non_null_rows or 0)
        distinct_int = int(distinct_exact or 0)
        null_prop = ((total_int - non_null_int) / total_int) if total_int > 0 else 1.0
        uniq_ratio = (distinct_int / non_null_int) if non_null_int > 0 else 0.0

        return {
            "total_rows": total_int,
            "non_null_rows": non_null_int,
            "distinct_count": distinct_int,
            "null_proportion": null_prop,
            "uniqueness_ratio": uniq_ratio,
            "exact_set": exact_set,
            "norm_set": norm_set,
        }

    def _extract_declared_relationships(
        self,
        table_names: list[str],
        schema: dict[str, Any],
        schema_fingerprint: str,
    ) -> list[dict[str, Any]]:
        declared: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for table_name in table_names:
            table_info = schema.get(table_name) or {}
            for fk in table_info.get("foreign_keys", []) or []:
                if not isinstance(fk, dict):
                    continue
                ref_table = fk.get("references_table")
                if not ref_table or ref_table not in schema:
                    continue
                local_cols = [str(c) for c in (fk.get("column") or [])]
                ref_cols = [str(c) for c in (fk.get("references_column") or [])]
                if not local_cols or len(local_cols) != len(ref_cols):
                    continue

                rel_id = make_relationship_id(
                    self.workspace_id, table_name, local_cols, ref_table, ref_cols
                )
                if rel_id in seen_ids:
                    continue
                seen_ids.add(rel_id)

                left_col_str = self._join_col_str(local_cols)
                right_col_str = self._join_col_str(ref_cols)
                is_composite = len(local_cols) > 1
                is_self_ref = table_name == ref_table

                cardinality = "unknown"
                evidence = ["Declared SQLite foreign key constraint."]
                if is_composite:
                    evidence.append(f"Composite key ({left_col_str}) -> ({right_col_str}).")
                if is_self_ref:
                    evidence.append("Self-referential relationship within the same table.")

                if not is_composite:
                    try:
                        l_stats = self._fetch_bounded_values(table_name, local_cols[0])
                        r_stats = self._fetch_bounded_values(ref_table, ref_cols[0])
                        l_u = l_stats["uniqueness_ratio"] >= self.DEFAULT_MIN_UNIQUENESS_RATIO
                        r_u = r_stats["uniqueness_ratio"] >= self.DEFAULT_MIN_UNIQUENESS_RATIO
                        if l_u and r_u:
                            cardinality = "one-to-one"
                        elif r_u:
                            cardinality = "many-to-one"
                        elif l_u:
                            cardinality = "one-to-many"
                        evidence.append(
                            f"Target uniqueness={r_stats['uniqueness_ratio']:.3f}, cardinality={cardinality}."
                        )
                    except Exception:
                        pass

                declared.append({
                    "relationship_id": rel_id,
                    "workspace_id": self.workspace_id,
                    "source_table": table_name,
                    "source_column": left_col_str,
                    "source_columns": local_cols,
                    "target_table": ref_table,
                    "target_column": right_col_str,
                    "target_columns": ref_cols,
                    "left_table": table_name,
                    "left_column": left_col_str,
                    "right_table": ref_table,
                    "right_column": right_col_str,
                    "is_composite": is_composite,
                    "is_self_referential": is_self_ref,
                    "relationship_type": "declared_foreign_key",
                    "status": "declared",
                    "verified": True,
                    "confidence": "declared",
                    "confidence_score": 1.0,
                    "confidence_level": "declared",
                    "cardinality": cardinality,
                    "direction": "self-referential" if is_self_ref else "left-to-right",
                    "exact_overlap_ratio": 1.0,
                    "normalized_overlap_ratio": 1.0,
                    "case_mismatch_only": False,
                    "requires_transformation_review": False,
                    "evidence": evidence,
                    "score_breakdown": {"declared_foreign_key": 1.0},
                    "schema_fingerprint": schema_fingerprint,
                })

        return declared

    def _evaluate_inferred_pair(
        self,
        left_table: str,
        left_col: dict[str, Any],
        right_table: str,
        right_col: dict[str, Any],
        stats_cache: dict[tuple[str, str], dict[str, Any]],
        schema_fingerprint: str,
    ) -> dict[str, Any] | None:
        l_name = str(left_col.get("name") or "")
        r_name = str(right_col.get("name") or "")
        if not l_name or not r_name:
            return None
        if left_table == right_table and l_name == r_name:
            return None

        name_sim, name_reasons = self.compute_name_similarity(left_table, l_name, right_table, r_name)
        if name_sim <= 0.0:
            return None

        type_compat = are_types_compatible(left_col.get("type"), right_col.get("type"))
        if type_compat <= 0.0:
            return None

        l_key = (left_table, l_name)
        r_key = (right_table, r_name)
        if l_key not in stats_cache:
            stats_cache[l_key] = self._fetch_bounded_values(left_table, l_name)
        if r_key not in stats_cache:
            stats_cache[r_key] = self._fetch_bounded_values(right_table, r_name)

        l_stats = stats_cache[l_key]
        r_stats = stats_cache[r_key]
        if l_stats["non_null_rows"] == 0 or r_stats["non_null_rows"] == 0:
            return None

        l_exact = l_stats["exact_set"]
        r_exact = r_stats["exact_set"]
        l_norm = l_stats["norm_set"]
        r_norm = r_stats["norm_set"]

        exact_inter = l_exact.intersection(r_exact)
        norm_inter = l_norm.intersection(r_norm)

        # If neither exact nor normalized overlap exists, reject coincidental names immediately.
        if not exact_inter and not norm_inter:
            return None

        exact_cov_l = len(exact_inter) / len(l_exact) if l_exact else 0.0
        exact_cov_r = len(exact_inter) / len(r_exact) if r_exact else 0.0
        norm_cov_l = len(norm_inter) / len(l_norm) if l_norm else 0.0
        norm_cov_r = len(norm_inter) / len(r_norm) if r_norm else 0.0

        l_unique = l_stats["uniqueness_ratio"] >= self.DEFAULT_MIN_UNIQUENESS_RATIO
        r_unique = r_stats["uniqueness_ratio"] >= self.DEFAULT_MIN_UNIQUENESS_RATIO

        # Determine direction & coverage relative to parent (referenced) side
        if l_unique and r_unique:
            cardinality = "one-to-one"
            src_tbl, src_col, tgt_tbl, tgt_col = left_table, l_name, right_table, r_name
            src_stats, tgt_stats = l_stats, r_stats
            exact_cov = min(exact_cov_l, exact_cov_r)
            norm_cov = min(norm_cov_l, norm_cov_r)
            ref_uniq = min(l_stats["uniqueness_ratio"], r_stats["uniqueness_ratio"])
            card_score = 1.0
        elif l_unique and not r_unique:
            cardinality = "many-to-one"
            # Child is right, Parent is left
            src_tbl, src_col, tgt_tbl, tgt_col = right_table, r_name, left_table, l_name
            src_stats, tgt_stats = r_stats, l_stats
            exact_cov = exact_cov_r
            norm_cov = norm_cov_r
            ref_uniq = l_stats["uniqueness_ratio"]
            card_score = 1.0
        elif r_unique and not l_unique:
            cardinality = "many-to-one"
            # Child is left, Parent is right
            src_tbl, src_col, tgt_tbl, tgt_col = left_table, l_name, right_table, r_name
            src_stats, tgt_stats = l_stats, r_stats
            exact_cov = exact_cov_l
            norm_cov = norm_cov_l
            ref_uniq = r_stats["uniqueness_ratio"]
            card_score = 1.0
        else:
            cardinality = "many-to-many"
            src_tbl, src_col, tgt_tbl, tgt_col = left_table, l_name, right_table, r_name
            src_stats, tgt_stats = l_stats, r_stats
            exact_cov = max(exact_cov_l, exact_cov_r)
            norm_cov = max(norm_cov_l, norm_cov_r)
            ref_uniq = max(l_stats["uniqueness_ratio"], r_stats["uniqueness_ratio"])
            card_score = 0.25

        case_mismatch_only = (exact_cov == 0.0 and norm_cov > 0.0)
        requires_transform_review = (exact_cov + 0.15 < norm_cov) or case_mismatch_only

        max_null = max(l_stats["null_proportion"], r_stats["null_proportion"])
        null_health = max(0.0, 1.0 - max_null)

        # Weighted heuristic score [0.0, 1.0]
        raw_score = (
            self.WEIGHTS["name_similarity"] * name_sim
            + self.WEIGHTS["type_compatibility"] * type_compat
            + self.WEIGHTS["exact_overlap"] * exact_cov
            + self.WEIGHTS["referenced_uniqueness"] * ref_uniq
            + self.WEIGHTS["cardinality_consistency"] * card_score
            + self.WEIGHTS["null_health"] * null_health
        )

        evidence = list(name_reasons)
        evidence.append(
            f"Compatible types ({left_col.get('type') or 'UNKNOWN'} <-> {right_col.get('type') or 'UNKNOWN'}, score={type_compat:.2f})."
        )
        evidence.append(
            f"Exact overlap={exact_cov:.3f} ({len(exact_inter)} distinct matches); case-folded overlap={norm_cov:.3f}."
        )
        evidence.append(
            f"Referenced uniqueness={ref_uniq:.3f}, cardinality={cardinality}."
        )

        # Penalties / guards
        if cardinality == "many-to-many":
            raw_score *= 0.60
            evidence.append("Penalty: neither column is unique (many-to-many candidate).")
        if max_null > 0.50:
            raw_score *= 0.70
            evidence.append(f"Penalty: high NULL proportion ({max_null:.2%}).")
        if min(l_stats["distinct_count"], r_stats["distinct_count"]) < self.DEFAULT_MIN_SAMPLE_COUNT:
            raw_score *= 0.75
            evidence.append("Penalty: insufficient sample evidence (< 2 distinct non-null values).")
        if requires_transform_review:
            raw_score = min(raw_score, 0.45)
            evidence.append(
                "Requires review: case-folded values match where exact SQLite '=' equality does not."
            )
        if exact_cov < 0.25 and not case_mismatch_only:
            raw_score *= 0.55
            evidence.append("Penalty: low exact value overlap.")

        score = round(max(0.0, min(1.0, raw_score)), 4)

        if score >= self.high_threshold:
            level = "high"
        elif score >= self.medium_threshold:
            level = "medium"
        else:
            level = "low"

        # Drop noise with low overlap AND low name similarity AND no case-mismatch signal
        if level == "low" and exact_cov < 0.25 and not case_mismatch_only:
            return None

        rel_id = make_relationship_id(self.workspace_id, src_tbl, src_col, tgt_tbl, tgt_col)
        return {
            "relationship_id": rel_id,
            "workspace_id": self.workspace_id,
            "source_table": src_tbl,
            "source_column": src_col,
            "source_columns": [src_col],
            "target_table": tgt_tbl,
            "target_column": tgt_col,
            "target_columns": [tgt_col],
            "left_table": src_tbl,
            "left_column": src_col,
            "right_table": tgt_tbl,
            "right_column": tgt_col,
            "is_composite": False,
            "is_self_referential": left_table == right_table,
            "relationship_type": "inferred_candidate",
            "status": "suggested",
            "verified": False,
            "confidence": level,
            "confidence_score": score,
            "confidence_level": level,
            "cardinality": cardinality,
            "direction": "self-referential" if left_table == right_table else "left-to-right",
            "matching_values": len(exact_inter),
            "exact_overlap_ratio": round(exact_cov, 4),
            "normalized_overlap_ratio": round(norm_cov, 4),
            "overlap_score": round(exact_cov, 4),
            "left_unique_ratio": round(src_stats["uniqueness_ratio"], 4),
            "right_unique_ratio": round(tgt_stats["uniqueness_ratio"], 4),
            "max_null_proportion": round(max_null, 4),
            "case_mismatch_only": case_mismatch_only,
            "requires_transformation_review": requires_transform_review,
            "evidence": evidence,
            "score_breakdown": {
                "name_similarity": round(name_sim, 4),
                "type_compatibility": round(type_compat, 4),
                "exact_overlap": round(exact_cov, 4),
                "normalized_overlap": round(norm_cov, 4),
                "referenced_uniqueness": round(ref_uniq, 4),
                "cardinality_consistency": round(card_score, 4),
                "null_health": round(null_health, 4),
                "final_heuristic_score": score,
            },
            "schema_fingerprint": schema_fingerprint,
            "note": (
                "Heuristic suggestion computed from multiple evidence signals. "
                "Requires explicit user confirmation before automatic JOIN use."
            ),
        }

    def discover(
        self,
        table_names: list[str],
        schema: dict[str, Any],
        schema_fingerprint: str = "",
    ) -> dict[str, Any]:
        """Discover declared FKs and multi-evidence inferred relationship candidates."""
        declared = self._extract_declared_relationships(table_names, schema, schema_fingerprint)
        declared_pairs = {
            (r["left_table"], r["left_column"], r["right_table"], r["right_column"])
            for r in declared
        } | {
            (r["right_table"], r["right_column"], r["left_table"], r["left_column"])
            for r in declared
        }

        stats_cache: dict[tuple[str, str], dict[str, Any]] = {}
        inferred: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        # Cross-table column pairs
        for i, lt in enumerate(table_names):
            l_cols = (schema.get(lt) or {}).get("columns", [])
            for rt in table_names[i + 1 :]:
                r_cols = (schema.get(rt) or {}).get("columns", [])
                for lc in l_cols:
                    for rc in r_cols:
                        if (lt, lc.get("name"), rt, rc.get("name")) in declared_pairs:
                            continue
                        cand = self._evaluate_inferred_pair(
                            lt, lc, rt, rc, stats_cache, schema_fingerprint
                        )
                        if cand is not None and cand["relationship_id"] not in seen_ids:
                            seen_ids.add(cand["relationship_id"])
                            inferred.append(cand)

            # Conservative self-referential scan (only distinct columns within same table)
            for c_idx, lc in enumerate(l_cols):
                for rc in l_cols[c_idx + 1 :]:
                    if (lt, lc.get("name"), lt, rc.get("name")) in declared_pairs:
                        continue
                    cand = self._evaluate_inferred_pair(
                        lt, lc, lt, rc, stats_cache, schema_fingerprint
                    )
                    if cand is not None and cand["relationship_id"] not in seen_ids:
                        seen_ids.add(cand["relationship_id"])
                        inferred.append(cand)

        inferred.sort(key=lambda r: (-r["confidence_score"], r["source_table"], r["target_table"]))
        return {
            "declared_relationships": declared,
            "inferred_relationships": inferred,
            "all_relationships": declared + inferred,
        }
