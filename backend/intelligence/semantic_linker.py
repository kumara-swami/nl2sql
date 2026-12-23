from __future__ import annotations

import re
from typing import Any

try:
    from ..language.multilingual_normalizer import (
        resolve_bilingual_token,
        strip_telugu_case_suffix,
    )
except ImportError:  # pragma: no cover - fallback when imported standalone
    from language.multilingual_normalizer import (  # type: ignore
        resolve_bilingual_token,
        strip_telugu_case_suffix,
    )


# Domain-independent SQL identifier abbreviation and synonym clusters.
TERM_SYNONYM_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"id", "identifier", "ident", "key", "pk", "fk", "code", "cd", "ref", "reference"}),
    frozenset({"nm", "name", "title", "label"}),
    frozenset({"no", "num", "number", "nbr"}),
    frozenset({"qty", "quantity", "count", "cnt", "units"}),
    frozenset({"amt", "amount", "price", "priced", "cost", "val", "value"}),
    frozenset({"salary", "salaries", "pay", "wage", "wages", "compensation"}),
    frozenset({"spend", "spent", "spending"}),
    frozenset({"tot", "total", "sum"}),
    frozenset({"avg", "average", "mean"}),
    frozenset({"min", "minimum", "lowest"}),
    frozenset({"max", "maximum", "highest"}),
    frozenset({"txn", "transaction", "trans"}),
    frozenset({"dt", "date", "day", "time", "ts", "timestamp"}),
    frozenset({"cust", "customer", "client", "buyer", "patron"}),
    frozenset({"prod", "product", "item", "sku", "merchandise"}),
    frozenset({"ord", "order", "purchase"}),
    frozenset({"emp", "employee", "staff", "worker"}),
    frozenset({"dept", "department", "division"}),
    frozenset({"addr", "address", "loc", "location"}),
    frozenset({"desc", "description", "details", "note", "notes"}),
    frozenset({"cat", "category", "type", "group"}),
    frozenset({"stat", "status", "state"}),
    frozenset({"pct", "percent", "percentage", "rate", "ratio"}),
    frozenset({"yr", "year"}),
    frozenset({"mo", "month"}),
)

_CANONICAL_SYNONYM: dict[str, str] = {}
for _idx, _group in enumerate(TERM_SYNONYM_GROUPS):
    _canon = sorted(_group)[0]
    for _term in _group:
        _CANONICAL_SYNONYM[_term] = f"syn_{_idx}"

_GENERIC_SINGLE_TOKENS = frozenset({
    "total", "sum", "average", "avg", "mean", "min", "minimum", "max", "maximum",
    "count", "value", "id", "exceed", "exceeds", "between", "top", "bottom",
    "first", "last", "five", "three", "expensive", "cheapest", "most",
})
_GENERIC_CANON_TOKENS = frozenset(
    _CANONICAL_SYNONYM.get(t, t) for t in _GENERIC_SINGLE_TOKENS
)
_STOPWORDS = frozenset({
    "the", "a", "an", "of", "for", "from", "in", "on", "at", "by", "to",
    "and", "or", "with", "show", "list", "get", "find", "give", "display",
    "what", "is", "are", "was", "were", "which", "who", "whose", "where",
    "how", "many", "much", "all", "every", "each", "they", "them", "their",
    "that", "those", "these", "this", "it", "its", "purchased", "bought",
    "ordered", "made", "has", "have", "had", "be", "been", "being", "as",
    "than", "sort", "sorted", "order", "ascending", "descending", "asc",
    "desc", "group", "grouped", "records", "rows", "entries", "table",
    "me", "please", "tell",
})


def _singularize(token: str) -> str:
    if len(token) <= 3:
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("sses") or token.endswith("xes") or token.endswith("ches") or token.endswith("shes"):
        return token[:-2]
    if token.endswith("s") and not token.endswith("ss") and not token.endswith("us"):
        return token[:-1]
    return token


def tokenize_identifier(value: str) -> list[str]:
    """Split CamelCase, snake_case, kebab-case, spaces, and punctuation into tokens."""
    if not value:
        return []
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value))
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    raw_tokens = re.findall(r"[a-z0-9]+", spaced.casefold())
    return [_singularize(tok) for tok in raw_tokens if tok]


def canonical_tokens(tokens: list[str]) -> list[str]:
    """Map tokens onto synonym-group keys for deterministic lightweight matching."""
    out: list[str] = []
    for tok in tokens:
        s = _singularize(tok.casefold())
        out.append(_CANONICAL_SYNONYM.get(s, s))
    return out


def classify_type_affinity(declared_type: str | None) -> str:
    """Normalize SQLite column type string into an affinity family."""
    t = str(declared_type or "").strip().upper()
    if not t:
        return "unknown"
    if "BOOL" in t:
        return "boolean"
    if "INT" in t:
        return "integer"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "real"
    if any(k in t for k in ("NUM", "DEC")):
        return "numeric"
    if any(k in t for k in ("DATE", "TIME")):
        return "temporal"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT", "VARCHAR", "STR")):
        return "text"
    if "BLOB" in t:
        return "blob"
    return "unknown"


def are_types_compatible(left_type: str | None, right_type: str | None) -> float:
    """Return compatibility weight in [0.0, 1.0] for two SQLite column types."""
    la = classify_type_affinity(left_type)
    ra = classify_type_affinity(right_type)
    if la == "unknown" or ra == "unknown":
        return 0.6
    if la == ra:
        return 1.0
    numeric_set = {"integer", "real", "numeric"}
    if la in numeric_set and ra in numeric_set:
        # INT <-> INT exact is 1.0; INT <-> REAL/NUMERIC is weaker.
        return 0.7
    if {la, ra} == {"temporal", "text"}:
        return 0.65
    return 0.0


def infer_column_role(
    column_name: str,
    declared_type: str | None,
    is_primary_key: bool = False,
    is_foreign_key: bool = False,
    uniqueness_ratio: float | None = None,
) -> str:
    """Classify a column's structural role without domain-specific hardcoding."""
    if is_primary_key:
        return "primary_key"
    if is_foreign_key:
        return "foreign_key"
    tokens = tokenize_identifier(column_name)
    canon = set(canonical_tokens(tokens))
    affinity = classify_type_affinity(declared_type)
    id_group = _CANONICAL_SYNONYM.get("id")
    if id_group and id_group in canon:
        return "identifier"
    if affinity == "temporal" or (_CANONICAL_SYNONYM.get("date") in canon):
        return "temporal"
    if affinity == "boolean":
        return "boolean"
    if affinity in {"integer", "real", "numeric"}:
        if uniqueness_ratio is not None and uniqueness_ratio >= 0.98 and tokens and tokens[-1] in {"id", "no", "num", "code"}:
            return "identifier"
        return "metric"
    if affinity == "text":
        if uniqueness_ratio is not None and uniqueness_ratio <= 0.35:
            return "categorical"
        return "attribute"
    return "attribute"


class SemanticColumnLinker:
    """
    Lightweight deterministic semantic linker between natural-language phrases
    and dynamic database schema fields.

    Combines exact normalized names, token overlap, word-order variations,
    configurable abbreviations/synonyms, table context, and type compatibility,
    while preserving genuine ambiguity for downstream clarification.
    """

    AMBIGUITY_MARGIN = 0.06
    MIN_LINK_CONFIDENCE = 0.55

    def __init__(
        self,
        schema: dict[str, Any],
        custom_synonyms: dict[str, str] | None = None,
    ):
        self.schema = schema or {}
        self.custom_synonyms = {
            _singularize(k.casefold()): _singularize(v.casefold())
            for k, v in (custom_synonyms or {}).items()
        }
        self._table_map = {
            name: info
            for name, info in self.schema.items()
            if isinstance(name, str) and not name.startswith("_") and isinstance(info, dict)
        }

    def _expand_tokens(self, tokens: list[str]) -> list[str]:
        out = []
        for tok in tokens:
            s_raw = resolve_bilingual_token(tok, self.custom_synonyms) or tok
            for sub in tokenize_identifier(s_raw) or [s_raw.casefold()]:
                s = _singularize(sub)
                s = self.custom_synonyms.get(s, s)
                out.append(_CANONICAL_SYNONYM.get(s, s))
        return out

    def _extract_query_phrases(self, question: str) -> list[str]:
        raw_tokens = re.findall(r"[a-z0-9_]+|[\u0C00-\u0C7F]+", question.casefold())
        phrases: list[str] = []
        current: list[str] = []
        for tok in raw_tokens:
            mapped_tok = resolve_bilingual_token(tok, self.custom_synonyms)
            effective_tokens = tokenize_identifier(mapped_tok) if mapped_tok else [tok]
            for etok in effective_tokens:
                if etok in _STOPWORDS:
                    if current:
                        phrases.append(" ".join(current))
                        current = []
                else:
                    current.append(etok)
        if current:
            phrases.append(" ".join(current))
        # Deduplicate preserving order
        seen: set[str] = set()
        result: list[str] = []
        for ph in phrases:
            if ph not in seen:
                seen.add(ph)
                result.append(ph)
        return result

    def _score_candidate(
        self,
        phrase: str,
        phrase_tokens: list[str],
        phrase_canon: list[str],
        table_name: str,
        col_info: dict[str, Any],
        primary_intent: str,
        mentioned_tables: set[str],
        intents: set[str] | None = None,
    ) -> dict[str, Any] | None:
        col_name = str(col_info.get("name") or "")
        if not col_name:
            return None

        col_tokens = tokenize_identifier(col_name)
        col_canon = self._expand_tokens(col_tokens)
        if not col_tokens:
            return None

        phrase_norm = re.sub(r"[^a-z0-9]+", "", phrase.casefold())
        col_norm = re.sub(r"[^a-z0-9]+", "", col_name.casefold())
        table_tokens = set(tokenize_identifier(table_name))
        table_canon = set(self._expand_tokens(list(table_tokens)))

        # Strip optional table context prefix when user wrote "customer name" and table is "customers"
        non_table_phrase_tokens = [t for t in phrase_tokens if t not in table_tokens]
        non_table_phrase_canon = [c for c in phrase_canon if c not in table_canon]

        evidence: list[str] = []
        match_method = ""
        base_score = 0.0

        p_set = set(phrase_tokens)
        c_set = set(col_tokens)
        pc_set = set(phrase_canon)
        cc_set = set(col_canon)

        if len(phrase_tokens) == 1 and phrase_tokens[0] in _GENERIC_SINGLE_TOKENS:
            return None

        # Skip treating bare schema table names (e.g. "customers", "orders", "products")
        # as partial column matches (like customer_id / order_date / product_name) on any table.
        all_table_token_sets = {frozenset(tokenize_identifier(t)) for t in self._table_map}
        if (
            frozenset(phrase_tokens) in all_table_token_sets
            and len(col_tokens) > len(phrase_tokens)
        ):
            return None

        if phrase_norm and phrase_norm == col_norm:
            match_method = "exact_normalized"
            base_score = 0.96
            evidence.append(f"Exact normalized identifier match '{col_name}'.")
        elif phrase_tokens == col_tokens:
            match_method = "exact_tokens"
            base_score = 0.94
            evidence.append("Exact token sequence match.")
        elif len(p_set) > 1 and p_set == c_set:
            match_method = "word_order_variation"
            base_score = 0.90
            evidence.append("All identifier tokens match regardless of word order.")
        elif len(pc_set) >= 1 and pc_set == cc_set:
            match_method = "synonym_and_token_match"
            base_score = 0.86
            evidence.append("Matched via domain-independent abbreviation/synonym expansion.")
        elif (
            non_table_phrase_tokens
            and len(col_tokens) >= 1
            and set(non_table_phrase_tokens) == c_set
            and table_tokens.intersection(p_set)
        ):
            match_method = "table_scoped_token_match"
            base_score = 0.89
            evidence.append(f"Table context '{table_name}' + exact column token match.")
        elif (
            non_table_phrase_canon
            and set(non_table_phrase_canon) == cc_set
            and table_canon.intersection(pc_set)
        ):
            match_method = "table_scoped_synonym_match"
            base_score = 0.84
            evidence.append(f"Table context '{table_name}' + synonym column match.")
        else:
            # Partial token / synonym overlap (require >= 1 meaningful overlap)
            raw_inter = p_set.intersection(c_set)
            canon_inter = pc_set.intersection(cc_set)
            if not raw_inter and not canon_inter:
                # Check sample value match inside phrase
                samples = [str(s).strip().casefold() for s in (col_info.get("sample_values") or []) if s is not None]
                if phrase.strip().casefold() in samples and len(phrase.strip()) >= 2:
                    return {
                        "table": table_name,
                        "column": col_name,
                        "match_method": "sample_value_match",
                        "compatibility_evidence": [f"Phrase matches observed sample value in {table_name}.{col_name}."],
                        "confidence": 0.78,
                    }
                return None

            # Penalize matching only on ultra-generic suffix like "id" unless table context also matches
            id_canon = _CANONICAL_SYNONYM.get("id")
            meaningful_canon = [t for t in canon_inter if t != id_canon]
            if not meaningful_canon and not table_canon.intersection(pc_set):
                return None

            union_len = len(pc_set | cc_set) or 1
            jaccard = len(canon_inter) / union_len
            # Coverage of column tokens when user phrase contains the column name + extras
            col_cov = len(canon_inter) / len(cc_set)
            phrase_cov = len(canon_inter) / len(pc_set)
            combined = 0.5 * jaccard + 0.3 * col_cov + 0.2 * phrase_cov
            if combined < 0.45:
                return None
            match_method = "token_similarity" if raw_inter else "synonym_similarity"
            base_score = min(0.82, 0.40 + 0.45 * combined)
            evidence.append(f"Token/synonym overlap ({len(canon_inter)}/{union_len}).")

        # Type-awareness & context adjustments
        affinity = classify_type_affinity(col_info.get("type"))
        intent_set = set(intents or set())
        if primary_intent:
            intent_set.add(primary_intent)
        agg_intents = intent_set.intersection({"average", "sum", "minimum", "maximum", "having"})
        if agg_intents:
            if affinity in {"integer", "real", "numeric"}:
                base_score += 0.04
                evidence.append(f"Numeric type '{col_info.get('type')}' compatible with '{primary_intent}'.")
            elif affinity == "text" and intent_set.intersection({"average", "sum"}) and "group" not in intent_set and "having" not in intent_set:
                base_score = max(0.0, base_score - 0.18)
                evidence.append(f"Text type '{col_info.get('type')}' penalized for '{primary_intent}'.")
        elif primary_intent in {"sort", "ranking"} and affinity in {"integer", "real", "numeric", "temporal"}:
            base_score += 0.02

        if table_name in mentioned_tables:
            base_score += 0.08
            evidence.append(f"Boosted by explicit table context '{table_name}'.")

        # Also check multi-word phrase containment inside question / column when column appears cleanly
        if base_score < self.MIN_LINK_CONFIDENCE:
            return None

        return {
            "table": table_name,
            "column": col_name,
            "type": col_info.get("type", ""),
            "match_method": match_method,
            "compatibility_evidence": evidence,
            "confidence": round(min(1.0, base_score), 4),
            "_rank_score": round(base_score, 4),
        }

    def link(
        self,
        question: str,
        intent: dict[str, Any] | None = None,
        mentioned_tables: list[str] | None = None,
    ) -> dict[str, Any]:
        """Link query phrases to schema columns with ambiguity preservation."""
        primary_intent = (intent or {}).get("primary_intent", "lookup")
        intent_set = set((intent or {}).get("intents") or [])
        if primary_intent:
            intent_set.add(primary_intent)
        table_set = set(mentioned_tables or [])
        phrases = self._extract_query_phrases(question)

        # Also inspect sliding 1..3-word subphrases so phrases like
        # "customers from city" surface "city" cleanly alongside multi-word phrases.
        candidate_windows: list[str] = []
        seen_windows: set[str] = set()
        for ph in phrases:
            if ph not in seen_windows:
                seen_windows.add(ph)
                candidate_windows.append(ph)
            words = ph.split()
            if len(words) > 1:
                for size in range(min(3, len(words)), 0, -1):
                    for i in range(len(words) - size + 1):
                        sub = " ".join(words[i : i + size])
                        if sub not in seen_windows:
                            seen_windows.add(sub)
                            candidate_windows.append(sub)

        links: list[dict[str, Any]] = []
        covered_columns: dict[tuple[str, str], float] = {}

        for phrase in candidate_windows:
            p_tokens = tokenize_identifier(phrase)
            if not p_tokens:
                continue
            p_canon = self._expand_tokens(p_tokens)

            candidates: list[dict[str, Any]] = []
            for table_name, info in self._table_map.items():
                for col in info.get("columns", []) or []:
                    if not isinstance(col, dict):
                        continue
                    scored = self._score_candidate(
                        phrase=phrase,
                        phrase_tokens=p_tokens,
                        phrase_canon=p_canon,
                        table_name=table_name,
                        col_info=col,
                        primary_intent=primary_intent,
                        mentioned_tables=table_set,
                        intents=intent_set,
                    )
                    if scored is not None:
                        candidates.append(scored)

            if not candidates:
                continue

            # If table(s) were explicitly mentioned and at least one strong candidate exists
            # on a mentioned table, discount unmentioned tables so clamping at 1.0 cannot collapse margin.
            if table_set and len(candidates) > 1:
                has_mentioned_hit = any(
                    c["table"] in table_set and c["confidence"] >= 0.75
                    for c in candidates
                )
                if has_mentioned_hit:
                    for c in candidates:
                        if c["table"] not in table_set:
                            c["_rank_score"] = round(max(0.0, c.get("_rank_score", c["confidence"]) - 0.08), 4)
                            c["confidence"] = round(max(0.0, min(1.0, c["confidence"] - 0.08)), 4)

            # If no table was explicitly mentioned, check if one table uniquely covers
            # a larger share of domain column concepts (excluding generic modifier tokens
            # like 'total' or 'average' so 'total sales' does not falsely match 'total_spent').
            if not table_set and len(candidates) > 1:
                table_names_present = {c["table"] for c in candidates}
                phrase_col_tables: dict[str, set[str]] = {}
                for ph2 in phrases:
                    ph2_norm = re.sub(r"[^a-z0-9]+", "", ph2.casefold())
                    ph2_raw = tokenize_identifier(ph2)
                    ph2_expanded = set(self._expand_tokens(ph2_raw))
                    ph2_domain = {t for t in ph2_expanded if t not in _GENERIC_CANON_TOKENS}
                    if not ph2_domain:
                        ph2_domain = ph2_expanded
                    for tn in table_names_present:
                        for col_obj in self._table_map[tn].get("columns", []) or []:
                            cname = str(col_obj.get("name") or "")
                            cnorm = re.sub(r"[^a-z0-9]+", "", cname.casefold())
                            ctoks = set(self._expand_tokens(tokenize_identifier(cname)))
                            if (ph2_norm and ph2_norm == cnorm) or ph2_domain.intersection(ctoks):
                                phrase_col_tables.setdefault(tn, set()).add(ph2)
                if phrase_col_tables:
                    best_cov = max(len(v) for v in phrase_col_tables.values())
                    covering_tbls = {t for t, v in phrase_col_tables.items() if len(v) == best_cov}
                    if len(covering_tbls) == 1 and best_cov >= 2:
                        only_cov = next(iter(covering_tbls))
                        for c in candidates:
                            if c["table"] != only_cov:
                                c["_rank_score"] = max(0.0, round(c.get("_rank_score", c["confidence"]) - 0.10, 4))
                                c["confidence"] = max(0.0, round(c["confidence"] - 0.10, 4))

            candidates.sort(key=lambda c: (-c.get("_rank_score", c["confidence"]), -c["confidence"], c["table"], c["column"]))
            top = candidates[0]
            top_rank = top.get("_rank_score", top["confidence"])
            close_alts = [
                c for c in candidates[1:]
                if (top_rank - c.get("_rank_score", c["confidence"])) <= self.AMBIGUITY_MARGIN
            ]

            # Avoid duplicating an identical single-word hit if a longer phrase already
            # cleanly matched that exact column with >= confidence.
            key = (top["table"], top["column"])
            if not close_alts and covered_columns.get(key, -1.0) >= top["confidence"]:
                continue

            if close_alts:
                selected_status = "ambiguous"
            else:
                selected_status = "selected"
                covered_columns[key] = top["confidence"]

            links.append({
                "original_query_phrase": phrase,
                "candidate_table": top["table"],
                "candidate_column": top["column"],
                "match_method": top["match_method"],
                "compatibility_evidence": top["compatibility_evidence"],
                "confidence": top["confidence"],
                "selected_status": selected_status,
                "alternative_candidates": [
                    {
                        "table": alt["table"],
                        "column": alt["column"],
                        "match_method": alt["match_method"],
                        "confidence": alt["confidence"],
                    }
                    for alt in close_alts[:5]
                ],
            })

        return {
            "links": links,
            "selected_columns": [
                {
                    "table": lk["candidate_table"],
                    "column": lk["candidate_column"],
                    "confidence": lk["confidence"],
                    "match_method": lk["match_method"],
                    "phrase": lk["original_query_phrase"],
                }
                for lk in links
                if lk["selected_status"] == "selected"
            ],
            "ambiguous_links": [lk for lk in links if lk["selected_status"] == "ambiguous"],
        }
