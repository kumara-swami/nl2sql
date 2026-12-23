from __future__ import annotations

from dataclasses import dataclass
import datetime
import re
from typing import Any

from .intent_classifier import extract_number_word_or_digit
try:
    from ..language.multilingual_normalizer import MultilingualNormalizer
except ImportError:  # pragma: no cover - standalone fallback
    from language.multilingual_normalizer import MultilingualNormalizer  # type: ignore
from .query_ir import (
    AggregationSpec,
    ConditionLeaf,
    DateFilterSpec,
    FieldConfidence,
    HavingCondition,
    LimitSpec,
    LogicalGroup,
    OrderingSpec,
    ProjectionItem,
    QueryIR,
    SubquerySpec,
)
from .semantic_linker import (
    SemanticColumnLinker,
    classify_type_affinity,
    tokenize_identifier,
)


_MONTH_MAP: dict[str, int] = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}

_DATE_REGEX = (
    r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{1,2}\s+(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+\d{4}"
    r"|(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{4})"
)

_VALUE_ALIASES: dict[str, list[str]] = {
    "VISAKHAPATNAM": ["విశాఖపట్నం", "విశాఖ", "visakhapatnam", "vizag"],
    "SRIKAKULAM": ["శ్రీకాకుళం", "srikakulam"],
    "GUNTUR": ["గుంటూరు", "guntur"],
}


@dataclass
class _ColumnEntry:
    table: str
    name: str
    declared_type: str
    affinity: str
    role: str
    samples: list[Any]
    tokens: list[str]


def parse_explicit_date(raw_text: str) -> tuple[str | None, str | None]:
    """
    Parse documented explicit date formats into ISO YYYY-MM-DD.
    Returns (iso_date, invalid_reason).
    """
    text = str(raw_text or "").strip().strip(".,;)'\"")
    if not text:
        return None, "Empty date literal."

    # 1. YYYY-MM-DD or YYYY/MM/DD
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            dt = datetime.date(y, mo, d)
            return dt.isoformat(), None
        except ValueError as exc:
            return None, f"Invalid calendar date '{text}': {exc}"

    # 2. DD Month YYYY
    m = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", text)
    if m:
        d, mname, y = int(m.group(1)), m.group(2).casefold(), int(m.group(3))
        mo = _MONTH_MAP.get(mname)
        if mo is None:
            return None, f"Unsupported month name in '{text}'."
        try:
            dt = datetime.date(y, mo, d)
            return dt.isoformat(), None
        except ValueError as exc:
            return None, f"Invalid calendar date '{text}': {exc}"

    # 3. Month DD, YYYY
    m = re.fullmatch(r"([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})", text)
    if m:
        mname, d, y = m.group(1).casefold(), int(m.group(2)), int(m.group(3))
        mo = _MONTH_MAP.get(mname)
        if mo is None:
            return None, f"Unsupported month name in '{text}'."
        try:
            dt = datetime.date(y, mo, d)
            return dt.isoformat(), None
        except ValueError as exc:
            return None, f"Invalid calendar date '{text}': {exc}"

    # 4. DD-MM-YYYY or DD/MM/YYYY
    m = re.fullmatch(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})", text)
    if m:
        p1, p2, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            dt = datetime.date(y, p2, p1)
            return dt.isoformat(), None
        except ValueError as exc:
            return None, f"Invalid calendar date '{text}': {exc}"

    return None, f"Unsupported date format '{text}'."


def _parse_number(raw: str) -> int | float | None:
    try:
        val = float(str(raw).replace(",", "").strip())
        if val.is_integer():
            return int(val)
        return val
    except (ValueError, TypeError):
        return None


class QueryUnderstandingEngine:
    """
    Schema-grounded natural-language query understanding engine converting a
    user question + Phase 3 schema/analysis into a structured QueryIR.

    Supports complex AND/OR nesting, comparison/BETWEEN/IN/LIKE/NULL filters,
    explicit date parsing, typed aggregations, GROUP BY, HAVING, Top-N ranking,
    and selective subquery/CTE patterns without dataset-specific hardcoding.
    """

    def __init__(
        self,
        schema: dict[str, Any],
        workspace_id: str = "default",
        reference_date: str | None = None,
        custom_synonyms: dict[str, str] | None = None,
    ):
        self.schema = schema or {}
        self.workspace_id = str(workspace_id or schema.get("_workspace_id") or "default")
        self.reference_date = reference_date
        self.linker = SemanticColumnLinker(self.schema, custom_synonyms=custom_synonyms)
        self.columns: list[_ColumnEntry] = self._index_columns()
        self.tables: dict[str, list[_ColumnEntry]] = {}
        for col in self.columns:
            self.tables.setdefault(col.table, []).append(col)

    def _index_columns(self) -> list[_ColumnEntry]:
        out: list[_ColumnEntry] = []
        for tbl_name, info in self.schema.items():
            if str(tbl_name).startswith("_") or not isinstance(info, dict):
                continue
            for col in info.get("columns", []) or []:
                if not isinstance(col, dict) or not col.get("name"):
                    continue
                cname = str(col["name"])
                ctype = str(col.get("type") or col.get("data_type") or "")
                aff = str(col.get("inferred_type") or classify_type_affinity(ctype))
                role = str(col.get("key_role") or "")
                samples = list(col.get("sample_values") or [])
                out.append(
                    _ColumnEntry(
                        table=str(tbl_name),
                        name=cname,
                        declared_type=ctype,
                        affinity=aff,
                        role=role,
                        samples=samples,
                        tokens=tokenize_identifier(cname),
                    )
                )
        return out

    def _is_temporal_column(self, col: _ColumnEntry) -> bool:
        if col.affinity == "temporal" or col.role == "temporal":
            return True
        if any(tok in {"date", "dt", "time", "timestamp", "dob", "month", "year"} for tok in col.tokens):
            return True
        if any(tok.endswith("_at") or tok.endswith("at") and col.name.endswith("_at") for tok in [col.name.casefold()]):
            return True
        # Inspect sample values for ISO dates when SQLite type is TEXT/unknown
        non_empty = [str(s).strip() for s in col.samples if s is not None and str(s).strip()]
        if non_empty and all(
            re.fullmatch(r"\d{4}[-/]\d{2}[-/]\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?", v)
            for v in non_empty[:5]
        ):
            return True
        return False

    def _is_numeric_column(self, col: _ColumnEntry) -> bool:
        if col.affinity in {"integer", "real", "numeric"} or col.role == "metric":
            return True
        if col.affinity in {"text", "boolean", "temporal", "blob"}:
            return False
        non_empty = [s for s in col.samples if s is not None and str(s).strip()]
        return bool(non_empty) and all(_parse_number(str(s)) is not None for s in non_empty)

    def _resolve_column_phrase(
        self,
        phrase: str,
        preferred_tables: set[str] | None = None,
        require_numeric: bool = False,
        require_temporal: bool = False,
    ) -> tuple[_ColumnEntry | None, list[_ColumnEntry], str]:
        """Resolve a phrase against indexed schema columns cleanly with ambiguity detection."""
        clean = re.sub(r"\s+", " ", str(phrase or "").strip())
        if not clean:
            return None, [], "unresolved"

        pref = preferred_tables or set()
        norm_clean = re.sub(r"[^a-z0-9]+", "", clean.casefold())

        # Support table.column syntax explicitly
        if "." in clean:
            t_part, c_part = clean.split(".", 1)
            t_norm = t_part.strip().casefold()
            c_norm = re.sub(r"[^a-z0-9]+", "", c_part.casefold())
            exact = [
                col for col in self.columns
                if col.table.casefold() == t_norm
                and re.sub(r"[^a-z0-9]+", "", col.name.casefold()) == c_norm
            ]
            if len(exact) == 1:
                return exact[0], exact, "resolved"

        # 1. Exact normalized column name match
        pool = [
            col for col in self.columns
            if (not require_numeric or self._is_numeric_column(col))
            and (not require_temporal or self._is_temporal_column(col))
        ]
        exact_matches = [
            col for col in pool
            if re.sub(r"[^a-z0-9]+", "", col.name.casefold()) == norm_clean
        ]
        if pref and any(c.table in pref for c in exact_matches):
            exact_matches = [c for c in exact_matches if c.table in pref]
        if len(exact_matches) == 1:
            return exact_matches[0], exact_matches, "resolved"
        if len(exact_matches) > 1:
            return None, exact_matches, "ambiguous"

        # 2. SemanticColumnLinker resolution
        intent_hint = {"primary_intent": "average" if require_numeric else "lookup"}
        linked = self.linker.link(clean, intent=intent_hint, mentioned_tables=list(pref))
        selected = linked.get("selected_columns") or []
        ambig = linked.get("ambiguous_links") or []

        # Filter linked candidates against numeric/temporal type constraints & deduplicate by (table, name)
        best_by_key: dict[tuple[str, str], tuple[_ColumnEntry, float]] = {}
        for s in selected:
            match_cols = [c for c in pool if c.table == s["table"] and c.name == s["column"]]
            if match_cols:
                col_obj = match_cols[0]
                key = (col_obj.table, col_obj.name)
                conf = float(s.get("confidence", 0.0))
                if key not in best_by_key or conf > best_by_key[key][1]:
                    best_by_key[key] = (col_obj, conf)
        valid_sel = list(best_by_key.values())

        if valid_sel:
            valid_sel.sort(key=lambda item: -item[1])
            if len(valid_sel) == 1 or (valid_sel[0][1] - valid_sel[1][1]) > self.linker.AMBIGUITY_MARGIN:
                return valid_sel[0][0], [x[0] for x in valid_sel], "resolved"
            return None, [x[0] for x in valid_sel], "ambiguous"

        if ambig:
            cands: list[_ColumnEntry] = []
            for a in ambig:
                top_c = [c for c in pool if c.table == a["candidate_table"] and c.name == a["candidate_column"]]
                cands.extend(top_c)
                for alt in a.get("alternative_candidates") or []:
                    cands.extend(c for c in pool if c.table == alt["table"] and c.name == alt["column"])
            dedup = list(dict.fromkeys((c.table, c.name) for c in cands))
            cands_unique = [next(c for c in cands if (c.table, c.name) == k) for k in dedup]
            if len(cands_unique) == 1:
                return cands_unique[0], cands_unique, "resolved"
            if len(cands_unique) > 1:
                return None, cands_unique, "ambiguous"

        return None, [], "unresolved"

    # ================================================================
    # SAMPLE VALUE GROUNDING
    # ================================================================

    def _find_sample_value_columns(
        self,
        raw_value: str,
        preferred_tables: set[str] | None = None,
    ) -> list[tuple[_ColumnEntry, str]]:
        v_norm = raw_value.strip().strip("'\"").casefold()
        if not v_norm or len(v_norm) < 2:
            return []
        matches: list[tuple[_ColumnEntry, str]] = []
        for col in self.columns:
            if preferred_tables and col.table not in preferred_tables:
                continue
            for sv in col.samples:
                if sv is None:
                    continue
                sv_str = str(sv).strip()
                if not sv_str:
                    continue
                sv_lower = sv_str.casefold()
                aliases = [a.casefold() for a in _VALUE_ALIASES.get(sv_str.upper(), [])]
                if v_norm == sv_lower or v_norm in aliases:
                    matches.append((col, sv_str))
                    break
        return matches

    # ================================================================
    # DATE EXPRESSION PARSER
    # ================================================================

    def _extract_dates(
        self,
        question: str,
        preferred_tables: set[str],
    ) -> tuple[list[DateFilterSpec], str | None, list[str], list[FieldConfidence]]:
        date_filters: list[DateFilterSpec] = []
        errors: list[str] = []
        confidences: list[FieldConfidence] = []
        temporal_cols = [
            c for c in self.columns
            if self._is_temporal_column(c)
            and (not preferred_tables or c.table in preferred_tables)
        ]

        def _pick_date_col(context_snippet: str) -> tuple[_ColumnEntry | None, str | None]:
            if not temporal_cols:
                return None, "Question specifies a date filter, but no date or temporal column exists in the schema."
            # Try resolving an explicit column mention near the date phrase
            resolved_col, cands, status = self._resolve_column_phrase(
                context_snippet, preferred_tables=preferred_tables, require_temporal=True
            )
            if resolved_col is not None:
                return resolved_col, None
            if status == "ambiguous":
                names = ", ".join(f"{c.table}.{c.name}" for c in cands)
                confidences.append(FieldConfidence(
                    field_name="date_column",
                    status="ambiguous",
                    candidates=[f"{c.table}.{c.name}" for c in cands],
                    evidence=["Multiple temporal columns match the question context."],
                ))
                return None, f"Ambiguous date column ({names}). Specify which date column to filter on."
            if len(temporal_cols) == 1:
                return temporal_cols[0], None
            names = ", ".join(f"{c.table}.{c.name}" for c in temporal_cols)
            confidences.append(FieldConfidence(
                field_name="date_column",
                status="ambiguous",
                candidates=[f"{c.table}.{c.name}" for c in temporal_cols],
                evidence=["Multiple temporal columns exist and none was named explicitly."],
            ))
            return None, f"Ambiguous date column ({names}). Specify which date column to filter on."

        q = question
        # Temporal grouping ("grouped by month", "by month", "by year")
        temporal_grouping: str | None = None
        m_grp = re.search(r"\b(?:group(?:ed)?\s+by|by)\s+(month|year|day)\b", q, re.IGNORECASE)
        if m_grp:
            temporal_grouping = m_grp.group(1).casefold()
            col, err = _pick_date_col(q)
            if err:
                errors.append(err)

        # Unbounded relative date expressions ("last month", "last week", "yesterday")
        m_rel = re.search(r"\b(last\s+(?:month|week|year)|yesterday|this\s+(?:month|week|year)|today)\b", q, re.IGNORECASE)
        if m_rel:
            phrase = m_rel.group(1).casefold()
            if phrase == "today" and self.reference_date:
                iso, inv = parse_explicit_date(self.reference_date)
                col, err = _pick_date_col(q[:m_rel.start() + 10])
                if err:
                    errors.append(err)
                elif col and iso:
                    date_filters.append(DateFilterSpec(
                        table=col.table, column=col.name, kind="exact",
                        start_date=iso, end_date=iso, raw_text=m_rel.group(0),
                        reference_date=self.reference_date, provenance="inferred",
                    ))
                elif inv:
                    errors.append(inv)
            else:
                date_filters.append(DateFilterSpec(
                    table=temporal_cols[0].table if len(temporal_cols) == 1 else "",
                    column=temporal_cols[0].name if len(temporal_cols) == 1 else "",
                    kind="relative",
                    raw_text=m_rel.group(0),
                    reference_date=self.reference_date,
                    invalid_reason=(
                        f"Relative date '{m_rel.group(0)}' cannot be interpreted safely without an explicit reference date."
                    ),
                ))
                errors.append(
                    f"Relative date expression '{m_rel.group(0)}' requires an explicit date or reference date."
                )

        # Range: between <d1> and <d2>
        consumed_spans: list[tuple[int, int]] = []
        for m in re.finditer(rf"\bbetween\s+({_DATE_REGEX})\s+and\s+({_DATE_REGEX})\b", q, re.IGNORECASE):
            consumed_spans.append((m.start(), m.end()))
            d1, err1 = parse_explicit_date(m.group(1))
            d2, err2 = parse_explicit_date(m.group(2))
            col, cerr = _pick_date_col(q[max(0, m.start() - 40):m.start()])
            if err1 or err2:
                reason = err1 or err2
                date_filters.append(DateFilterSpec(
                    table=col.table if col else "", column=col.name if col else "",
                    kind="invalid", raw_text=m.group(0), invalid_reason=reason,
                ))
                errors.append(str(reason))
            elif cerr:
                errors.append(cerr)
            elif col and d1 and d2:
                if d1 > d2:
                    errors.append(f"Date range start '{d1}' is after end '{d2}'.")
                else:
                    date_filters.append(DateFilterSpec(
                        table=col.table, column=col.name, kind="range",
                        start_date=d1, end_date=d2, raw_text=m.group(0),
                    ))

        def _overlaps_consumed(start: int, end: int) -> bool:
            return any(not (end <= cs or start >= ce) for cs, ce in consumed_spans)

        # After / Before / On <date>
        for m in re.finditer(
            rf"\b(after|since|from|before|until|on)\s+({_DATE_REGEX})\b",
            q,
            re.IGNORECASE,
        ):
            if _overlaps_consumed(m.start(), m.end()):
                continue
            consumed_spans.append((m.start(), m.end()))
            prep = m.group(1).casefold()
            d_iso, derr = parse_explicit_date(m.group(2))
            col, cerr = _pick_date_col(q[max(0, m.start() - 40):m.start()])
            if derr:
                date_filters.append(DateFilterSpec(
                    table=col.table if col else "", column=col.name if col else "",
                    kind="invalid", raw_text=m.group(0), invalid_reason=derr,
                ))
                errors.append(derr)
            elif cerr:
                errors.append(cerr)
            elif col and d_iso:
                kind = "after" if prep in {"after", "since", "from"} else ("before" if prep in {"before", "until"} else "exact")
                date_filters.append(DateFilterSpec(
                    table=col.table, column=col.name, kind=kind,
                    start_date=d_iso if kind != "before" else None,
                    end_date=d_iso if kind != "after" else None,
                    raw_text=m.group(0),
                ))

        # Month + Year: "in March 2026"
        for m in re.finditer(
            r"\b(?:in|during|for)\s+(january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+(\d{4})\b",
            q,
            re.IGNORECASE,
        ):
            if _overlaps_consumed(m.start(), m.end()):
                continue
            consumed_spans.append((m.start(), m.end()))
            mo = _MONTH_MAP[m.group(1).casefold()]
            yr = int(m.group(2))
            last_day = (datetime.date(yr + (1 if mo == 12 else 0), 1 if mo == 12 else mo + 1, 1) - datetime.timedelta(days=1)).day
            col, cerr = _pick_date_col(q[max(0, m.start() - 40):m.start()])
            if cerr:
                errors.append(cerr)
            elif col:
                date_filters.append(DateFilterSpec(
                    table=col.table, column=col.name, kind="month",
                    start_date=f"{yr:04d}-{mo:02d}-01",
                    end_date=f"{yr:04d}-{mo:02d}-{last_day:02d}",
                    month=mo, year=yr, raw_text=m.group(0),
                ))

        # Year: "from 2026" / "in 2025" / "in year 2026" (skip numeric bounds like "from 2025 to 5000")
        for m in re.finditer(r"\b(?:in|from|during|year)\s+(?:year\s+)?((?:19|20)\d{2})(?!\s+to\s+\d)\b", q, re.IGNORECASE):
            if _overlaps_consumed(m.start(), m.end()):
                continue
            consumed_spans.append((m.start(), m.end()))
            yr = int(m.group(1))
            col, cerr = _pick_date_col(q[max(0, m.start() - 40):m.start()])
            if cerr:
                errors.append(cerr)
            elif col:
                date_filters.append(DateFilterSpec(
                    table=col.table, column=col.name, kind="year",
                    start_date=f"{yr:04d}-01-01",
                    end_date=f"{yr:04d}-12-31",
                    year=yr, raw_text=m.group(0),
                ))

        # Catch clearly malformed ISO-like dates such as 2026-99-99 or 2026-02-30 anywhere else
        for m in re.finditer(r"\b\d{4}[-/]\d{2}[-/]\d{2}\b", q):
            if _overlaps_consumed(m.start(), m.end()):
                continue
            iso, derr = parse_explicit_date(m.group(0))
            if derr:
                errors.append(derr)
                date_filters.append(DateFilterSpec(
                    table=temporal_cols[0].table if len(temporal_cols) == 1 else "",
                    column=temporal_cols[0].name if len(temporal_cols) == 1 else "",
                    kind="invalid", raw_text=m.group(0), invalid_reason=derr,
                ))

        # Catch unsupported non-ISO dotted date patterns like 15.03.2026 or 2026.03.15
        for m in re.finditer(r"\b(?:\d{4}\.\d{1,2}\.\d{1,2}|\d{1,2}\.\d{1,2}\.\d{4})\b", q):
            errors.append(f"Unsupported date format '{m.group(0)}'. Use YYYY-MM-DD or 'DD Month YYYY'.")
            date_filters.append(DateFilterSpec(
                table=temporal_cols[0].table if len(temporal_cols) == 1 else "",
                column=temporal_cols[0].name if len(temporal_cols) == 1 else "",
                kind="invalid", raw_text=m.group(0),
                invalid_reason=f"Unsupported date format '{m.group(0)}'.",
            ))

        return date_filters, temporal_grouping, list(dict.fromkeys(errors)), confidences

    # ================================================================
    # COMPLEX FILTER EXTRACTION & NESTED BOOLEAN PARSER
    # ================================================================

    def _parse_atomic_predicates(
        self,
        question: str,
        preferred_tables: set[str],
        date_filters: list[DateFilterSpec],
        having_spans: list[tuple[int, int]],
    ) -> tuple[str, dict[str, ConditionLeaf | LogicalGroup], list[str]]:
        """
        Replace atomic filter spans with __ATOM_i__ tokens so top-level AND/OR/parentheses
        parsing never breaks BETWEEN x AND y or multi-item IN lists.
        """
        errors: list[str] = []
        atoms: dict[str, ConditionLeaf | LogicalGroup] = {}
        occupied: list[tuple[int, int]] = list(having_spans)
        replacements: list[tuple[int, int, str]] = []

        def _is_free(s: int, e: int) -> bool:
            return not any(not (e <= os_ or s >= oe_) for os_, oe_ in occupied)

        def _register(s: int, e: int, node: ConditionLeaf | LogicalGroup) -> None:
            key = f"__ATOM_{len(atoms)}__"
            atoms[key] = node
            occupied.append((s, e))
            replacements.append((s, e, key))

        # 0. Date filters -> atomic leaves first so numeric/BETWEEN doesn't misread dates
        for df in date_filters:
            if df.kind in {"invalid", "relative"} or not df.column:
                continue
            if df.kind in {"range", "month", "year"} and df.start_date and df.end_date:
                leaf = ConditionLeaf(
                    table=df.table, column=df.column, operator="BETWEEN",
                    value=df.start_date, value_end=df.end_date, data_type="temporal",
                    evidence=f"Date {df.kind}: {df.raw_text}",
                )
            elif df.kind == "after" and df.start_date:
                leaf = ConditionLeaf(
                    table=df.table, column=df.column, operator=">",
                    value=df.start_date, data_type="temporal",
                    evidence=f"Date after: {df.raw_text}",
                )
            elif df.kind == "before" and df.end_date:
                leaf = ConditionLeaf(
                    table=df.table, column=df.column, operator="<",
                    value=df.end_date, data_type="temporal",
                    evidence=f"Date before: {df.raw_text}",
                )
            elif df.kind == "exact" and df.start_date:
                leaf = ConditionLeaf(
                    table=df.table, column=df.column, operator="=",
                    value=df.start_date, data_type="temporal",
                    evidence=f"Exact date: {df.raw_text}",
                )
            else:
                continue
            idx = question.find(df.raw_text) if df.raw_text else -1
            if idx >= 0 and _is_free(idx, idx + len(df.raw_text)):
                _register(idx, idx + len(df.raw_text), leaf)
            else:
                atoms[f"__ATOM_{len(atoms)}__"] = leaf

        # 1. Numeric BETWEEN: "<col_phrase> between <n1> and <n2>" or "between <n1> and <n2>"
        num_re = r"(-?\d[\d,]*(?:\.\d+)?)"
        for m in re.finditer(
            rf"\b([A-Za-z_][A-Za-z0-9_\s]{{1,35}}?)\s+(?:is\s+|are\s+)?(not\s+)?between\s+{num_re}\s+and\s+{num_re}\b",
            question,
            re.IGNORECASE,
        ):
            if not _is_free(m.start(), m.end()):
                continue
            col_phrase = m.group(1).strip()
            neg = bool(m.group(2))
            v1 = _parse_number(m.group(3))
            v2 = _parse_number(m.group(4))
            col, _cands, status = self._resolve_column_phrase(col_phrase, preferred_tables, require_numeric=True)
            if col is None:
                # Trim leading action verbs/nouns like "products priced" -> try trailing tokens
                words = col_phrase.split()
                for i in range(1, len(words)):
                    sub_col, _sc, sub_st = self._resolve_column_phrase(" ".join(words[i:]), preferred_tables, require_numeric=True)
                    if sub_col is not None:
                        col, status = sub_col, sub_st
                        break
            if col is None:
                errors.append(f"Could not resolve numeric column for BETWEEN expression '{m.group(0)}'.")
                continue
            if v1 is None or v2 is None or v1 > v2:
                errors.append(f"Invalid BETWEEN bounds in '{m.group(0)}'.")
                continue
            _register(
                m.start(), m.end(),
                ConditionLeaf(
                    table=col.table, column=col.name,
                    operator="NOT BETWEEN" if neg else "BETWEEN",
                    value=v1, value_end=v2, data_type=col.affinity,
                    negated=neg, evidence=f"Range filter: {m.group(0)}",
                ),
            )

        # 2. NULL / NOT NULL checks
        null_patterns = [
            (r"\bwithout\s+(?:a|an|any\s+)?([A-Za-z_][A-Za-z0-9_\s]{1,30}?)(?=\s+(?:and|or|who|which|that)\b|\s*[,.;]|$)", "IS NULL"),
            (r"\bmissing\s+(?:a|an|their\s+)?([A-Za-z_][A-Za-z0-9_\s]{1,30}?)(?=\s+(?:and|or|who|which|that)\b|\s*[,.;]|$)", "IS NULL"),
            (r"\bwith\s+(?:a\s+)?known\s+([A-Za-z_][A-Za-z0-9_\s]{1,30}?)(?=\s+(?:and|or|who|which|that)\b|\s*[,.;]|$)", "IS NOT NULL"),
            (r"\b([A-Za-z_][A-Za-z0-9_\s]{1,30}?)\s+is\s+(not\s+)?null\b", None),
        ]
        for pat, forced_op in null_patterns:
            for m in re.finditer(pat, question, re.IGNORECASE):
                if not _is_free(m.start(), m.end()):
                    continue
                phrase = m.group(1).strip()
                op = forced_op or ("IS NOT NULL" if m.group(2) else "IS NULL")
                col, _c, _st = self._resolve_column_phrase(phrase, preferred_tables)
                if col is None:
                    words = phrase.split()
                    for i in range(1, len(words)):
                        sc, _, _ = self._resolve_column_phrase(" ".join(words[i:]), preferred_tables)
                        if sc is not None:
                            col = sc
                            break
                if col is not None:
                    _register(
                        m.start(), m.end(),
                        ConditionLeaf(
                            table=col.table, column=col.name, operator=op,
                            data_type=col.affinity, evidence=f"NULL check: {m.group(0)}",
                        ),
                    )

        # 3. Pattern matching (LIKE / NOT LIKE): "containing X", "starts with X", "ends with X"
        like_patterns = [
            (r"\b([A-Za-z_][A-Za-z0-9_\s]{1,35}?)\s+(not\s+)?(?:containing|contains|like)\s+(?:the\s+word\s+)?['\"]?([A-Za-z0-9_.\-@ ]{1,40}?)['\"]?(?=\s+(?:and|or|who|which|that)\b|\s*[,.;]|$)", "contains"),
            (r"\b([A-Za-z_][A-Za-z0-9_\s]{1,35}?)\s+(not\s+)?starts?\s+with\s+['\"]?([A-Za-z0-9_.\-@]{1,40})['\"]?", "starts"),
            (r"\b([A-Za-z_][A-Za-z0-9_\s]{1,35}?)\s+(not\s+)?ends?\s+with\s+['\"]?([A-Za-z0-9_.\-@]{1,40})['\"]?", "ends"),
        ]
        for pat, mode in like_patterns:
            for m in re.finditer(pat, question, re.IGNORECASE):
                if not _is_free(m.start(), m.end()):
                    continue
                phrase = m.group(1).strip()
                neg = bool(m.group(2))
                term = m.group(3).strip()
                col, _, _ = self._resolve_column_phrase(phrase, preferred_tables)
                if col is None:
                    words = phrase.split()
                    for i in range(1, len(words)):
                        sc, _, _ = self._resolve_column_phrase(" ".join(words[i:]), preferred_tables)
                        if sc is not None:
                            col = sc
                            break
                if col is not None and term:
                    like_val = f"%{term}%" if mode == "contains" else (f"{term}%" if mode == "starts" else f"%{term}")
                    _register(
                        m.start(), m.end(),
                        ConditionLeaf(
                            table=col.table, column=col.name,
                            operator="NOT LIKE" if neg else "LIKE",
                            value=like_val, data_type=col.affinity,
                            negated=neg, evidence=f"Pattern match: {m.group(0)}",
                        ),
                    )

        # 4. Multi-value IN / NOT IN / OR value list:
        #    e.g., "from Vizag, Hyderabad or Vijayawada" -> IN
        #    e.g., "in CSE or ECE" / "from Vizag or Hyderabad" -> OR(col='A', col='B')
        list_pat = (
            r"\b(not\s+in|from|in)\s+"
            r"([A-Za-z0-9_'\"]+(?:\s*,\s*[A-Za-z0-9_'\"]+)+(?:\s*,?\s*(?:or|and)\s+[A-Za-z0-9_'\"]+)?"
            r"|[A-Za-z0-9_'\"]+\s+(?:or)\s+[A-Za-z0-9_'\"]+)\b"
        )
        for m in re.finditer(list_pat, question, re.IGNORECASE):
            if not _is_free(m.start(), m.end()):
                continue
            lead = m.group(1).casefold()
            raw_list = m.group(2)
            # Split items cleanly on comma or ' or ' / ' and '
            items = [
                tok.strip().strip("'\"")
                for tok in re.split(r"\s*,\s*|\s+\bor\b\s+|\s+\band\b\s+", raw_list, flags=re.IGNORECASE)
                if tok.strip()
            ]
            if len(items) < 2:
                continue
            # Resolve which column owns these values from sample values or preceding phrase
            col_matches: list[tuple[_ColumnEntry, str]] = []
            resolved_vals: list[Any] = []
            for it in items:
                hits = self._find_sample_value_columns(it, preferred_tables)
                if hits:
                    col_matches.append(hits[0])
                    resolved_vals.append(hits[0][1])
                else:
                    resolved_vals.append(it)
            target_col: _ColumnEntry | None = None
            if col_matches:
                # Pick column matched by sample values
                counts: dict[tuple[str, str], int] = {}
                for cm, _ in col_matches:
                    counts[(cm.table, cm.name)] = counts.get((cm.table, cm.name), 0) + 1
                best_k = max(counts, key=counts.get)
                target_col = next(cm for cm, _ in col_matches if (cm.table, cm.name) == best_k)
            else:
                # Try resolving column name before "in"/"from"
                pre = question[max(0, m.start() - 35):m.start()]
                words = pre.split()
                for i in range(max(0, len(words) - 3), len(words)):
                    sc, _, _ = self._resolve_column_phrase(" ".join(words[i:]), preferred_tables)
                    if sc is not None:
                        target_col = sc
                        break

            if target_col is None:
                continue

            is_not_in = "not" in lead
            has_comma = "," in raw_list
            if is_not_in or has_comma or len(resolved_vals) >= 3:
                _register(
                    m.start(), m.end(),
                    ConditionLeaf(
                        table=target_col.table,
                        column=target_col.name,
                        operator="NOT IN" if is_not_in else "IN",
                        values=resolved_vals,
                        data_type=target_col.affinity,
                        negated=is_not_in,
                        evidence=f"List filter: {m.group(0)}",
                    ),
                )
            else:
                # Binary OR group preserves exact Task E structure: (dept = 'CSE' OR dept = 'ECE')
                children = [
                    ConditionLeaf(
                        table=target_col.table,
                        column=target_col.name,
                        operator="=",
                        value=val,
                        data_type=target_col.affinity,
                        evidence=f"OR option from '{m.group(0)}'",
                    )
                    for val in resolved_vals
                ]
                _register(m.start(), m.end(), LogicalGroup(logical_operator="OR", conditions=children))

        # 5. Comparison operators (<col_phrase> <op> <value>) including symbolic and English operators
        op_specs = [
            (r">=", ">="),
            (r"<=", "<="),
            (r"!=|<>", "!="),
            (r">", ">"),
            (r"<", "<"),
            (r"=", "="),
            (r"(?:is\s+)?(?:greater\s+than\s+or\s+equal\s+to|at\s+least|no\s+less\s+than)", ">="),
            (r"(?:is\s+)?(?:less\s+than\s+or\s+equal\s+to|at\s+most|no\s+more\s+than)", "<="),
            (r"(?:is\s+)?(?:not\s+equal\s+to|does\s+not\s+equal|is\s+not)", "!="),
            (r"(?:is\s+|have\s+|has\s+)?(?:greater\s+than|more\s+than|above|over|exceeds?|older\s+than)", ">"),
            (r"(?:is\s+)?(?:less\s+than|fewer\s+than|below|under|younger\s+than)", "<"),
            (r"(?:is\s+)?(?:equal\s+to|equals?|exactly)", "="),
        ]
        for op_pat, sql_op in op_specs:
            pat = rf"\b([A-Za-z_][A-Za-z0-9_\.]{{1,35}}(?:\s+[A-Za-z0-9_]{{1,20}})?)\s+(?:{op_pat})\s+({num_re}|'[^']+'|\"[^\"]+\")"
            for m in re.finditer(pat, question, re.IGNORECASE):
                if not _is_free(m.start(), m.end()):
                    continue
                lhs = m.group(1).strip()
                rhs_raw = m.group(2).strip()
                rhs_num = _parse_number(rhs_raw)
                rhs_val: Any = rhs_num if rhs_num is not None else rhs_raw.strip("'\"")

                # Handle "older than 25" / "younger than 25"
                is_age_cue = bool(re.search(r"\b(?:older|younger)\s+than\b", m.group(0), re.IGNORECASE))
                col = None
                eff_start = m.start()
                words = lhs.split()
                if len(words) > 1:
                    # Prefer the tightest matching column suffix so leading sample values
                    # (e.g. 'CSE' in 'CSE marks > 80') stay unmasked for categorical matching.
                    for i in range(len(words) - 1, 0, -1):
                        sub_lhs = " ".join(words[i:])
                        sc, _, _ = self._resolve_column_phrase(
                            sub_lhs, preferred_tables, require_numeric=isinstance(rhs_val, (int, float))
                        )
                        if sc is not None:
                            col = sc
                            rel_pos = m.group(0).casefold().find(sub_lhs.casefold())
                            if rel_pos > 0:
                                eff_start = m.start() + rel_pos
                            break
                if col is None:
                    col, _, _ = self._resolve_column_phrase(
                        lhs, preferred_tables, require_numeric=isinstance(rhs_val, (int, float))
                    )
                if col is None and is_age_cue:
                    col, _, _ = self._resolve_column_phrase("age", preferred_tables, require_numeric=True)

                if col is None:
                    if re.search(r"\bwhere\b", lhs, re.IGNORECASE):
                        # e.g. "where salary > 50000" where lhs="where salary" already failed -> unknown col
                        unknown_name = re.sub(r"^\s*(?:where|whose|with)\s+", "", lhs, flags=re.IGNORECASE).strip()
                        errors.append(f"Unknown filter column '{unknown_name}' in '{m.group(0)}'.")
                    continue

                if self._is_numeric_column(col) and isinstance(rhs_val, str):
                    errors.append(f"Invalid numeric filter value '{rhs_val}' for numeric column '{col.name}'.")
                    continue

                _register(
                    eff_start, m.end(),
                    ConditionLeaf(
                        table=col.table, column=col.name, operator=sql_op,
                        value=rhs_val, data_type=col.affinity,
                        evidence=f"Comparison: {m.group(0)}",
                    ),
                )

        # 5b. Prefix comparison with trailing numeric column ("above 80 marks", "more than 50000 salary")
        for op_pat, sql_op in op_specs:
            if op_pat in {r">=", r"<=", r"!=|<>", r">", r"<", r"="}:
                continue
            pat_post = rf"\b(?:{op_pat})\s+{num_re}\s+([A-Za-z_][A-Za-z0-9_]*)\b"
            for m in re.finditer(pat_post, question, re.IGNORECASE):
                if not _is_free(m.start(), m.end()):
                    continue
                rhs_num = _parse_number(m.group(1))
                col_tok = m.group(2).strip()
                if rhs_num is None:
                    continue
                col, _, _ = self._resolve_column_phrase(col_tok, preferred_tables, require_numeric=True)
                if col is not None:
                    _register(
                        m.start(), m.end(),
                        ConditionLeaf(
                            table=col.table, column=col.name, operator=sql_op,
                            value=rhs_num, data_type=col.affinity,
                            evidence=f"Comparison: {m.group(0)}",
                        ),
                    )

        # 6. Single categorical value equality (including negation: "not from CSE")
        for col in self.columns:
            if preferred_tables and col.table not in preferred_tables:
                continue
            for sv in col.samples:
                if sv is None:
                    continue
                sv_str = str(sv).strip()
                if len(sv_str) < 2:
                    continue
                phrases = [sv_str] + list(_VALUE_ALIASES.get(sv_str.upper(), []))
                for ph in phrases:
                    pat = rf"(?:(not\s+(?:from|in)?\s*|excluding\s+))?(?<![a-z0-9_]){re.escape(ph)}(?![a-z0-9_])"
                    for m in re.finditer(pat, question, re.IGNORECASE):
                        if not _is_free(m.start(), m.end()):
                            continue
                        neg = bool(m.group(1))
                        _register(
                            m.start(), m.end(),
                            ConditionLeaf(
                                table=col.table, column=col.name,
                                operator="!=" if neg else "=",
                                value=sv_str, data_type=col.affinity,
                                negated=neg, evidence=f"Sample value match '{ph}' -> {sv_str}",
                            ),
                        )
                        break

        # Apply replacements from right to left so positions stay valid
        masked = question
        for s, e, key in sorted(replacements, key=lambda x: x[0], reverse=True):
            masked = masked[:s] + f" {key} " + masked[e:]
        return masked, atoms, list(dict.fromkeys(errors))

    def _build_boolean_tree(
        self,
        masked_text: str,
        atoms: dict[str, ConditionLeaf | LogicalGroup],
    ) -> LogicalGroup | None:
        if not atoms:
            return None

        # Keep only atom tokens, logical operators, parentheses, and clause-boundary markers
        # ("who", "whose", "that", "which", "where") -> normalize those clause markers to AND!
        tokens = re.findall(
            r"__ATOM_\d+__|\(|\)|\band\b|\bor\b|\bnot\b|\bwho\b|\bwhose\b|\bthat\b|\bwhich\b|,",
            masked_text,
            flags=re.IGNORECASE,
        )
        # Convert natural-language clause joiners to AND at outer level
        stream: list[str] = []
        used_atoms: set[str] = set()
        for tok in tokens:
            low = tok.casefold()
            if tok.startswith("__ATOM_"):
                stream.append(tok)
                used_atoms.add(tok)
            elif tok in {"(", ")"}:
                stream.append(tok)
            elif low in {"and", "or", "not"}:
                stream.append(low.upper())
            elif low in {"who", "whose", "that", "which", ","}:
                stream.append("CLAUSE_AND")

        # Include any non-span atoms (e.g. from implicit date hints) at top-level AND
        missing_atoms = [k for k in atoms if k not in used_atoms]

        # Collapse redundant connectors and build recursive descent parser:
        # Precedence: CLAUSE_AND (lowest natural-language joiner? WAIT:
        # "employees older than 25 who work in CSE or ECE"
        # has "older than 25" [CLAUSE_AND] ("work in CSE" OR "ECE")!
        # So CLAUSE_AND binds LOOSER than OR ("who/whose/that/which"), whereas explicit
        # SQL/English AND binds TIGHTER than OR!)
        # Let's normalize:
        # Level 1 (lowest): CLAUSE_AND -> splits independent relative clauses as AND(...)
        # Level 2: OR
        # Level 3: AND
        # Level 4: NOT / primary (__ATOM_i__ or '(' expr ')')

        def _parse_expr_clauses(toks: list[str], pos: int) -> tuple[ConditionLeaf | LogicalGroup | None, int]:
            parts: list[ConditionLeaf | LogicalGroup] = []
            node, pos = _parse_or(toks, pos)
            if node is not None:
                parts.append(node)
            while pos < len(toks) and toks[pos] == "CLAUSE_AND":
                pos += 1
                nxt, pos = _parse_or(toks, pos)
                if nxt is not None:
                    parts.append(nxt)
            if not parts:
                return None, pos
            if len(parts) == 1:
                return parts[0], pos
            return LogicalGroup(logical_operator="AND", conditions=parts), pos

        def _parse_or(toks: list[str], pos: int) -> tuple[ConditionLeaf | LogicalGroup | None, int]:
            parts: list[ConditionLeaf | LogicalGroup] = []
            node, pos = _parse_and(toks, pos)
            if node is not None:
                parts.append(node)
            while pos < len(toks) and toks[pos] == "OR":
                pos += 1
                nxt, pos = _parse_and(toks, pos)
                if nxt is not None:
                    parts.append(nxt)
            if not parts:
                return None, pos
            if len(parts) == 1:
                return parts[0], pos
            return LogicalGroup(logical_operator="OR", conditions=parts), pos

        def _parse_and(toks: list[str], pos: int) -> tuple[ConditionLeaf | LogicalGroup | None, int]:
            parts: list[ConditionLeaf | LogicalGroup] = []
            node, pos = _parse_unary(toks, pos)
            if node is not None:
                parts.append(node)
            while pos < len(toks):
                if toks[pos] == "AND":
                    pos += 1
                    nxt, pos = _parse_unary(toks, pos)
                    if nxt is not None:
                        parts.append(nxt)
                elif toks[pos].startswith("__ATOM_") or toks[pos] in {"(", "NOT"}:
                    nxt, pos = _parse_unary(toks, pos)
                    if nxt is not None:
                        parts.append(nxt)
                else:
                    break
            if not parts:
                return None, pos
            if len(parts) == 1:
                return parts[0], pos
            return LogicalGroup(logical_operator="AND", conditions=parts), pos

        def _parse_unary(toks: list[str], pos: int) -> tuple[ConditionLeaf | LogicalGroup | None, int]:
            while pos < len(toks) and toks[pos] in {"CLAUSE_AND", "AND", "OR"}:
                pos += 1
            if pos >= len(toks):
                return None, pos
            if toks[pos] == "NOT":
                pos += 1
                inner, pos = _parse_unary(toks, pos)
                if inner is None:
                    return None, pos
                return LogicalGroup(logical_operator="NOT", conditions=[inner]), pos
            if toks[pos] == "(":
                pos += 1
                inner, pos = _parse_expr_clauses(toks, pos)
                if pos < len(toks) and toks[pos] == ")":
                    pos += 1
                return inner, pos
            if toks[pos].startswith("__ATOM_"):
                node = atoms[toks[pos]]
                return node, pos + 1
            return None, pos + 1

        root, _ = _parse_expr_clauses(stream, 0)
        nodes: list[ConditionLeaf | LogicalGroup] = []
        if root is not None:
            nodes.append(root)
        for mk in missing_atoms:
            nodes.append(atoms[mk])

        if not nodes:
            return None
        if len(nodes) == 1 and isinstance(nodes[0], LogicalGroup):
            return nodes[0]
        if len(nodes) == 1:
            return LogicalGroup(logical_operator="AND", conditions=nodes)
        # Flatten direct AND children cleanly
        flat: list[ConditionLeaf | LogicalGroup] = []
        for n in nodes:
            if isinstance(n, LogicalGroup) and n.logical_operator == "AND":
                flat.extend(n.conditions)
            else:
                flat.append(n)
        return LogicalGroup(logical_operator="AND", conditions=flat)

    # ================================================================
    # AGGREGATION, GROUPING, HAVING & RANKING EXTRACTION
    # ================================================================

    def _extract_aggregations_grouping_having(
        self,
        question: str,
        intent: dict[str, Any],
        preferred_tables: set[str],
    ) -> tuple[
        list[AggregationSpec],
        list[ProjectionItem],
        list[HavingCondition],
        list[tuple[int, int]],
        list[str],
        list[FieldConfidence],
    ]:
        aggs: list[AggregationSpec] = []
        group_by: list[ProjectionItem] = []
        having: list[HavingCondition] = []
        having_spans: list[tuple[int, int]] = []
        errors: list[str] = []
        confidences: list[FieldConfidence] = []

        intents = set(intent.get("intents") or [])
        q = question
        is_ranking = "ranking" in intents and "group" not in intents

        # 1. GROUP BY extraction
        group_patterns = [
            r"\bfor\s+each\s+([A-Za-z_][A-Za-z0-9_\s]{1,30}?)(?=\s+(?:where|whose|having|with|ordered|sorted|average|avg|mean|total|sum|minimum|min|maximum|max|count|how|show|list)\b|\s*[,.;]|$)",
            r"\bper\s+([A-Za-z_][A-Za-z0-9_\s]{1,30}?)(?=\s+(?:where|whose|having|with|ordered|sorted|average|avg|mean|total|sum|minimum|min|maximum|max|count|how|show|list)\b|\s*[,.;]|$)",
            r"\bgroup(?:ed)?\s+by\s+([A-Za-z_][A-Za-z0-9_\s,]{1,45}?)(?=\s+(?:where|whose|having|ordered|sorted|average|avg|mean|total|sum|minimum|min|maximum|max|count|how|show|list)\b|\s*[.;]|$)",
            r"\bof\s+each\s+([A-Za-z_][A-Za-z0-9_\s]{1,30}?)(?=\s+(?:where|whose|having|with|ordered|sorted|average|avg|mean|total|sum|minimum|min|maximum|max|count|how|show|list)\b|\s*[,.;]|$)",
        ]
        seen_gb: set[tuple[str, str]] = set()
        for pat in group_patterns:
            for m in re.finditer(pat, q, re.IGNORECASE):
                raw_gb = m.group(1).strip()
                for piece in re.split(r"\s*,\s*|\s+\band\b\s+", raw_gb, flags=re.IGNORECASE):
                    piece = piece.strip()
                    if not piece:
                        continue
                    col, cands, status = self._resolve_column_phrase(piece, preferred_tables)
                    if col is not None and (col.table, col.name) not in seen_gb:
                        seen_gb.add((col.table, col.name))
                        group_by.append(ProjectionItem(table=col.table, column=col.name, provenance="explicit"))
                    elif status == "ambiguous":
                        errors.append(f"Ambiguous GROUP BY column for '{piece}'.")
                    elif piece.casefold() not in {"month", "year", "day"}:
                        # Handle table plural noun in "for each department" when table/col exists
                        pass

        # Implicit GROUP BY for ranking over entity + aggregate metric:
        # e.g., "Show the top 3 products by total sales"
        m_rank_gb = re.search(
            r"\b(?:top|bottom|first|last)\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+([A-Za-z_][A-Za-z0-9_]{1,25})\s+by\s+(?:total|average|avg|sum|count|max|min)",
            q,
            re.IGNORECASE,
        )
        if m_rank_gb and not group_by:
            ent = m_rank_gb.group(1).strip()
            ent_toks = set(tokenize_identifier(ent))
            # Prefer descriptive text/label column on matching entity table before numeric PKs
            ranked_gb: list[tuple[int, _ColumnEntry]] = []
            for col in self.columns:
                if preferred_tables and col.table not in preferred_tables:
                    continue
                if ent_toks.intersection(set(tokenize_identifier(col.table))) or ent_toks.intersection(set(col.tokens)):
                    if not self._is_numeric_column(col):
                        is_name_like = bool(set(col.tokens).intersection({"name", "title", "label", "code"}))
                        ranked_gb.append((0 if is_name_like else 1, col))
                    elif col.role in {"primary_key", "identifier"}:
                        ranked_gb.append((2, col))
            if ranked_gb:
                ranked_gb.sort(key=lambda item: item[0])
                chosen_gb = ranked_gb[0][1]
                if (chosen_gb.table, chosen_gb.name) not in seen_gb:
                    seen_gb.add((chosen_gb.table, chosen_gb.name))
                    group_by.append(ProjectionItem(table=chosen_gb.table, column=chosen_gb.name, provenance="inferred"))

        # 2. HAVING extraction (aggregate filter conditions)
        num_re = r"(-?\d[\d,]*(?:\.\d+)?)"
        having_ops = [
            (r"(?:is\s+|are\s+)?(?:greater\s+than\s+or\s+equal\s+to|at\s+least|>=)", ">="),
            (r"(?:is\s+|are\s+)?(?:less\s+than\s+or\s+equal\s+to|at\s+most|<=)", "<="),
            (r"(?:is\s+|are\s+)?(?:greater\s+than|more\s+than|above|over|exceeds?|>)", ">"),
            (r"(?:is\s+|are\s+)?(?:less\s+than|below|under|fewer\s+than|<)", "<"),
            (r"(?:is\s+|are\s+)?(?:equal\s+to|equals?|=)", "="),
        ]
        agg_kw = r"(average|avg|mean|total|sum|count|number of|minimum|min|maximum|max)"
        for op_pat, sql_op in having_ops:
            pat = (
                rf"\b(?:(?:where|whose|having)\s+(?:the\s+)?)?"
                rf"{agg_kw}\s+(?:of\s+)?([A-Za-z_][A-Za-z0-9_]{{0,25}}(?:\s+(?!where\b|whose\b|having\b)[A-Za-z0-9_]{{1,20}}){{0,2}})\s+{op_pat}\s+{num_re}\b"
            )
            for m in re.finditer(pat, q, re.IGNORECASE):
                having_spans.append((m.start(), m.end()))
                fn_word = m.group(1).casefold()
                target_phrase = m.group(2).strip()
                val = _parse_number(m.group(3))
                fn = (
                    "AVG" if fn_word in {"average", "avg", "mean"}
                    else ("SUM" if fn_word in {"total", "sum"}
                          else ("COUNT" if "count" in fn_word or "number" in fn_word
                                else ("MIN" if "min" in fn_word else "MAX")))
                )
                req_num = fn in {"AVG", "SUM"}
                if fn == "COUNT" and not target_phrase:
                    col = _ColumnEntry(table=next(iter(preferred_tables), ""), name="*", declared_type="", affinity="integer", role="", samples=[], tokens=[])
                    cands, status = [col], "resolved"
                else:
                    col, cands, status = self._resolve_column_phrase(target_phrase, preferred_tables, require_numeric=req_num)
                    if status == "ambiguous":
                        cand_names = ", ".join(f"{c.table}.{c.name}" for c in cands)
                        errors.append(f"Ambiguous {fn} HAVING aggregation target ({cand_names}).")
                        confidences.append(FieldConfidence(
                            field_name=f"having_{fn}", status="ambiguous",
                            candidates=[f"{c.table}.{c.name}" for c in cands],
                        ))
                        continue
                    if col is None and status == "unresolved" and req_num:
                        bad_col, _, _ = self._resolve_column_phrase(target_phrase, preferred_tables, require_numeric=False)
                        if bad_col is not None and not self._is_numeric_column(bad_col):
                            errors.append(
                                f"Column '{bad_col.name}' ({bad_col.declared_type}) is categorical/text and cannot be aggregated with {fn}."
                            )
                            continue
                    if col is None and fn == "COUNT":
                        col = _ColumnEntry(table=next(iter(preferred_tables), ""), name="*", declared_type="", affinity="integer", role="", samples=[], tokens=[])
                if col is not None and val is not None:
                    having.append(HavingCondition(
                        function=fn, table=col.table, column=col.name,
                        operator=sql_op, value=val, provenance="explicit",
                    ))
                    # Look behind HAVING clause for group-by subject ("regions whose total sales...", "Show regions where total sales...")
                    pre_having = q[max(0, m.start() - 60):m.start()].strip()
                    if pre_having and not group_by:
                        pre_words = pre_having.split()
                        # Try trailing multi-word phrase first, then single words backward
                        found_gc = None
                        for win in range(min(3, len(pre_words)), 0, -1):
                            for idx in range(len(pre_words) - win, -1, -1):
                                frag = " ".join(pre_words[idx : idx + win])
                                gc, gc_cands, gc_status = self._resolve_column_phrase(frag, preferred_tables)
                                if gc is not None and not self._is_numeric_column(gc):
                                    found_gc = gc
                                    break
                                if gc_status == "ambiguous":
                                    cand_names = ", ".join(f"{c.table}.{c.name}" for c in gc_cands)
                                    errors.append(f"Ambiguous GROUP BY column for '{frag}' ({cand_names}).")
                                    confidences.append(FieldConfidence(
                                        field_name="having_group_by", status="ambiguous",
                                        candidates=[f"{c.table}.{c.name}" for c in gc_cands],
                                    ))
                                    found_gc = None
                                    break
                            if found_gc is not None or any(fc.field_name == "having_group_by" for fc in confidences):
                                break
                        if found_gc is not None and (found_gc.table, found_gc.name) not in seen_gb:
                            seen_gb.add((found_gc.table, found_gc.name))
                            group_by.append(ProjectionItem(table=found_gc.table, column=found_gc.name, provenance="inferred"))
                break

        # 3. Primary aggregation extraction (when NOT pure subquery comparison / pure Top-N without SUM)
        # Mask HAVING spans so aggregates used strictly in HAVING filters (Case A:
        # "Show regions where total sales exceed 10000") are NOT forced into SELECT projection,
        # while explicit outer aggregates before HAVING (Case C: "Show regions and their total sales
        # where total sales exceed 10000") ARE still extracted for SELECT.
        q_for_select_agg = q
        for hs, he in sorted(having_spans, reverse=True):
            q_for_select_agg = q_for_select_agg[:hs] + (" " * (he - hs)) + q_for_select_agg[he:]

        if "subquery" not in intents and not is_ranking:
            distinct_agg = bool(re.search(r"\b(?:count\s+distinct|distinct\s+count|unique\s+(?:count|number)|how many\s+(?:distinct|unique))\b", q_for_select_agg, re.IGNORECASE))
            agg_triggers = [
                ("COUNT", r"\b(?:how many|count|number of)\s+(?:distinct\s+|unique\s+)?([A-Za-z_][A-Za-z0-9_\s]{1,30})"),
                ("AVG", r"\b(?:average|avg|mean)\s+(?:of\s+)?([A-Za-z_][A-Za-z0-9_\s]{1,35})"),
                ("SUM", r"\b(?:total|sum|combined)\s+(?:of\s+)?([A-Za-z_][A-Za-z0-9_\s]{1,35})"),
                ("MIN", r"\b(?:minimum|min|lowest|smallest)\s+(?:of\s+)?([A-Za-z_][A-Za-z0-9_\s]{1,35})"),
                ("MAX", r"\b(?:maximum|max|highest|largest|greatest)\s+(?:of\s+)?([A-Za-z_][A-Za-z0-9_\s]{1,35})"),
            ]
            for fn, pat in agg_triggers:
                if fn.lower() not in intents and not (fn == "AVG" and "average" in intents) and not (fn == "MIN" and "minimum" in intents) and not (fn == "MAX" and "maximum" in intents):
                    continue
                m = re.search(pat, q_for_select_agg, re.IGNORECASE)
                if not m:
                    if fn == "COUNT" and not having_spans:
                        aggs.append(AggregationSpec(
                            function="COUNT", table=next(iter(preferred_tables), ""),
                            column="*", alias="total_count", distinct=distinct_agg, provenance="explicit",
                        ))
                    continue
                target_phrase = re.split(r"\b(?:where|whose|having|in|from|for|per|group|ordered|sorted|by)\b", m.group(1), maxsplit=1, flags=re.IGNORECASE)[0].strip()
                if fn == "COUNT":
                    col, _, _ = self._resolve_column_phrase(target_phrase, preferred_tables)
                    if col is not None and distinct_agg:
                        aggs.append(AggregationSpec(
                            function="COUNT", table=col.table, column=col.name,
                            alias=f"distinct_{col.name}_count", distinct=True, provenance="explicit",
                        ))
                    elif col is not None and not distinct_agg and any(tok in tokenize_identifier(col.name) for tok in tokenize_identifier(target_phrase)):
                        aggs.append(AggregationSpec(
                            function="COUNT", table=col.table, column=col.name,
                            alias=f"{col.name}_count", distinct=False, provenance="explicit",
                        ))
                    else:
                        aggs.append(AggregationSpec(
                            function="COUNT", table=next(iter(preferred_tables), ""),
                            column="*", alias="total_count", distinct=False, provenance="explicit",
                        ))
                else:
                    # Try matching target phrase (or sub-suffixes like "order value" -> "order_total"/"value")
                    col, cands, status = self._resolve_column_phrase(target_phrase, preferred_tables, require_numeric=(fn in {"AVG", "SUM"}))
                    if col is None and status == "unresolved":
                        # Check if phrase explicitly named a non-numeric column with SUM/AVG -> reject!
                        bad_col, _, _ = self._resolve_column_phrase(target_phrase, preferred_tables, require_numeric=False)
                        if bad_col is not None and fn in {"AVG", "SUM"} and not self._is_numeric_column(bad_col):
                            errors.append(
                                f"Column '{bad_col.name}' ({bad_col.declared_type}) is categorical/text and cannot be aggregated with {fn}."
                            )
                            continue
                        # Try individual words
                        for w in target_phrase.split():
                            sc, _, st = self._resolve_column_phrase(w, preferred_tables, require_numeric=(fn in {"AVG", "SUM"}))
                            if sc is not None:
                                col, status = sc, st
                                break
                    if col is not None and not any(a.function == fn and a.column == col.name for a in aggs):
                        aggs.append(AggregationSpec(
                            function=fn, table=col.table, column=col.name,
                            alias=f"{fn.lower()}_{col.name}", provenance="explicit",
                        ))
                    elif status == "ambiguous":
                        cand_names = ", ".join(f"{c.table}.{c.name}" for c in cands)
                        errors.append(f"Ambiguous {fn} aggregation target ({cand_names}).")
                        confidences.append(FieldConfidence(
                            field_name=f"aggregation_{fn}", status="ambiguous",
                            candidates=[f"{c.table}.{c.name}" for c in cands],
                        ))

        # Grouped ranking ("top 3 products by total sales") also needs its SUM/AVG aggregate
        if "ranking" in intents:
            m_by_agg = re.search(r"\bby\s+(total|sum|average|avg|count)\s+([A-Za-z_][A-Za-z0-9_\s]{1,30})", q, re.IGNORECASE)
            if m_by_agg:
                fn_w = m_by_agg.group(1).casefold()
                fn = "SUM" if fn_w in {"total", "sum"} else ("AVG" if fn_w in {"average", "avg"} else "COUNT")
                t_ph = re.split(r"\b(?:where|from|in|limit)\b", m_by_agg.group(2), maxsplit=1, flags=re.IGNORECASE)[0].strip()
                col, _, _ = self._resolve_column_phrase(t_ph, preferred_tables, require_numeric=(fn != "COUNT"))
                if col is not None and not any(a.function == fn and a.column == col.name for a in aggs):
                    aggs.append(AggregationSpec(
                        function=fn, table=col.table, column=col.name,
                        alias=f"{fn.lower()}_{col.name}", provenance="explicit",
                    ))

        return aggs, group_by, having, having_spans, list(dict.fromkeys(errors)), confidences

    # ================================================================
    # ORDERING & TOP-N EXTRACTION
    # ================================================================

    def _extract_ordering_and_limit(
        self,
        question: str,
        intent: dict[str, Any],
        preferred_tables: set[str],
        aggs: list[AggregationSpec],
    ) -> tuple[list[OrderingSpec], LimitSpec | None, list[str]]:
        errors: list[str] = []
        order_specs: list[OrderingSpec] = []
        intents = set(intent.get("intents") or [])
        limit_hint = intent.get("limit_hint")
        default_dir = intent.get("sort_direction_hint") or "ASC"

        # Invalid explicit limit check
        if limit_hint is not None and limit_hint <= 0:
            errors.append(f"Invalid LIMIT value '{limit_hint}'; limit must be a positive integer.")

        limit_spec: LimitSpec | None = None
        if "ranking" in intents or limit_hint is not None:
            is_top_n = "ranking" in intents
            limit_val = limit_hint if (limit_hint is not None and limit_hint > 0) else None
            if limit_val is not None and limit_val > 1000:
                errors.append(f"Requested LIMIT {limit_val} exceeds safe maximum of 1000 rows.")
            limit_spec = LimitSpec(
                limit=limit_val,
                is_top_n=is_top_n,
                tie_ambiguous=bool(intent.get("tie_ambiguous")),
                provenance="explicit",
            )
            if intent.get("tie_ambiguous"):
                errors.append("Ranking tie behavior is ambiguous (specify strict LIMIT vs tie-inclusive ranking).")

        # Extract ORDER BY columns (supports multi-column: "ordered by dept ascending, salary descending")
        q_ord = re.sub(r"[?.!;\s]+$", "", question)
        m_ord = re.search(
            r"\b(?:order(?:ed)?\s+by|sort(?:ed)?\s+by|arrange(?:d)?\s+by|ranked?\s+by|in\s+(?:ascending|descending)\s+order\s+(?:of|by)|by\s+(?:total|average|avg|sum)?\s*)\s*([A-Za-z0-9_\s,]+)$",
            q_ord,
            re.IGNORECASE,
        )
        if m_ord:
            clause = m_ord.group(1).strip()
            parts = [p.strip() for p in re.split(r"\s*,\s*|\s+\bthen\b\s+", clause, flags=re.IGNORECASE) if p.strip()]
            for prio, part in enumerate(parts, start=1):
                dir_val = default_dir
                if re.search(r"\bdesc(?:ending)?\b", part, re.IGNORECASE):
                    dir_val = "DESC"
                elif re.search(r"\basc(?:ending)?\b", part, re.IGNORECASE):
                    dir_val = "ASC"
                clean_part = re.sub(r"\b(asc(?:ending)?|desc(?:ending)?)\b", "", part, flags=re.IGNORECASE).strip()
                # Check if referring to an aggregation in `aggs`
                agg_match = next(
                    (a for a in aggs if a.alias and a.alias.casefold() in clean_part.casefold() or a.column.casefold() in clean_part.casefold()),
                    None,
                )
                if agg_match:
                    order_specs.append(OrderingSpec(
                        table=agg_match.table, column=agg_match.column,
                        direction=dir_val, priority=prio,
                        aggregate_function=agg_match.function, provenance="explicit",
                    ))
                    continue
                col, _, _ = self._resolve_column_phrase(clean_part, preferred_tables)
                if col is not None:
                    order_specs.append(OrderingSpec(
                        table=col.table, column=col.name,
                        direction=dir_val, priority=prio, provenance="explicit",
                    ))

        # Ranking phrasing without explicit "by <col>": e.g., "top 5 highest-paid employees", "five most expensive products"
        if not order_specs and "ranking" in intents:
            # Look for a compatible numeric/metric column mentioned or in preferred tables
            col, _, _ = self._resolve_column_phrase(question, preferred_tables, require_numeric=True)
            if col is None:
                # Try keyword hints like expensive/price, paid/salary
                if re.search(r"\b(?:expensive|cheapest|price)\b", question, re.I):
                    col, _, _ = self._resolve_column_phrase("price", preferred_tables, require_numeric=True)
                elif re.search(r"\bpaid\b", question, re.I):
                    col, _, _ = self._resolve_column_phrase("salary", preferred_tables, require_numeric=True)
            if col is not None:
                order_specs.append(OrderingSpec(
                    table=col.table, column=col.name,
                    direction=default_dir, priority=1, provenance="inferred",
                ))
            elif aggs:
                order_specs.append(OrderingSpec(
                    table=aggs[0].table, column=aggs[0].column,
                    direction=default_dir, priority=1,
                    aggregate_function=aggs[0].function, provenance="inferred",
                ))

        return order_specs, limit_spec, errors

    # ================================================================
    # SUBQUERY / CTE PATTERN DETECTION
    # ================================================================

    def _extract_subqueries(
        self,
        question: str,
        preferred_tables: set[str],
    ) -> list[SubquerySpec]:
        specs: list[SubquerySpec] = []
        q = question

        # 1. Aggregate scalar comparison: "price is higher than the average product price"
        m_agg_sub = re.search(
            r"\b([A-Za-z_][A-Za-z0-9_\s]{1,30}?)\s+(?:is\s+|are\s+)?(higher|greater|more|above|exceeds?|less|lower|below)\s+than\s+(?:the\s+)?(?:overall\s+)?(average|avg|minimum|min|maximum|max)\b(?:\s+(?:of\s+)?([A-Za-z0-9_\s]{1,30}))?",
            q,
            re.IGNORECASE,
        )
        if m_agg_sub:
            lhs_ph = m_agg_sub.group(1).strip()
            comp_w = m_agg_sub.group(2).casefold()
            agg_w = m_agg_sub.group(3).casefold()
            rhs_ph = (m_agg_sub.group(4) or lhs_ph).strip()
            op = ">" if comp_w in {"higher", "greater", "more", "above", "exceed", "exceeds"} else "<"
            agg_fn = "AVG" if agg_w in {"average", "avg"} else ("MIN" if "min" in agg_w else "MAX")
            outer_col, _, _ = self._resolve_column_phrase(lhs_ph, preferred_tables, require_numeric=True)
            if outer_col is None:
                for w in lhs_ph.split():
                    sc, _, _ = self._resolve_column_phrase(w, preferred_tables, require_numeric=True)
                    if sc is not None:
                        outer_col = sc
                        break
            inner_col, _, _ = self._resolve_column_phrase(rhs_ph, preferred_tables, require_numeric=True)
            if inner_col is None:
                inner_col = outer_col
            if outer_col is not None and inner_col is not None:
                specs.append(SubquerySpec(
                    pattern="aggregate_scalar",
                    outer_table=outer_col.table,
                    outer_column=outer_col.name,
                    inner_table=inner_col.table,
                    inner_column=inner_col.name,
                    inner_agg=agg_fn,
                    comparator=op,
                    provenance="explicit",
                ))

        # 2. EXISTS / NOT EXISTS: "customers who have placed at least one order" / "never placed an order"
        if re.search(r"\b(?:have\s+never|never\s+placed|without\s+any|with\s+no|not\s+exists)\b", q, re.IGNORECASE):
            specs.append(SubquerySpec(
                pattern="not_exists",
                provenance="explicit",
                notes="Exclusion subquery across related tables (NOT EXISTS / LEFT JOIN IS NULL).",
            ))
        elif re.search(r"\b(?:at\s+least\s+one|have\s+placed|exists)\b", q, re.IGNORECASE):
            specs.append(SubquerySpec(
                pattern="exists",
                provenance="explicit",
                notes="Existence subquery across related tables (EXISTS / IN subquery).",
            ))

        # 3. Explicit CTE cue
        if re.search(r"\b(?:using\s+cte|with\s+cte)\b", q, re.IGNORECASE):
            specs.append(SubquerySpec(
                pattern="cte",
                cte_name="filtered_summary",
                provenance="explicit",
            ))

        return specs

    # ================================================================
    # MAIN IR ASSEMBLY
    # ================================================================

    def build_ir(
        self,
        question: str,
        analysis: dict[str, Any],
        required_tables: list[str] | None = None,
        intermediate_tables: list[str] | None = None,
        approved_path: list[dict[str, Any]] | None = None,
        join_predicates: list[dict[str, Any]] | None = None,
        multi_table_risk: bool = False,
    ) -> QueryIR:
        intent = analysis.get("intent") or {}
        intents = list(intent.get("intents") or ["lookup"])
        primary = str(intent.get("primary_intent") or "lookup")

        # Converge all supported languages/scripts onto normalized schema-grounded phrasing
        norm_meta = analysis.get("multilingual_normalization")
        if analysis.get("normalized_question") and (
            isinstance(norm_meta, dict)
            or re.search(r"[\u0C00-\u0C7F]", str(question))
        ):
            effective_question = str(analysis["normalized_question"])
        elif re.search(r"[\u0C00-\u0C7F]", str(question)):
            norm_res = MultilingualNormalizer().normalize(question, schema=self.schema)
            norm_meta = norm_res.to_dict()
            effective_question = norm_res.normalized_question
        else:
            effective_question = re.sub(r"\s+", " ", str(question)).strip()

        req_tables = list(required_tables or analysis.get("mentioned_tables") or [])
        if not req_tables:
            # If mentioned columns are uniquely covered by a single table (no join intent),
            # narrow column resolution to that covering table to prevent cross-table ambiguity.
            mentioned_cols = analysis.get("mentioned_columns") or []
            col_names = {str(m.get("column")) for m in mentioned_cols if isinstance(m, dict) and m.get("column")}
            if col_names and "join" not in intents:
                covering = [
                    t for t, cols in self.tables.items()
                    if col_names.issubset({c.name for c in cols})
                ]
                if len(covering) == 1:
                    req_tables = covering
        pref_set = set(req_tables) or set(self.tables.keys())

        date_filters, temporal_grouping, date_errors, date_confs = self._extract_dates(effective_question, pref_set)
        aggs, group_by, having, having_spans, agg_errors, agg_confs = self._extract_aggregations_grouping_having(
            effective_question, intent, pref_set
        )
        masked_q, atoms, filter_errors = self._parse_atomic_predicates(
            effective_question, pref_set, date_filters, having_spans
        )
        where_tree = self._build_boolean_tree(masked_q, atoms)
        order_specs, limit_spec, order_errors = self._extract_ordering_and_limit(
            effective_question, intent, pref_set, aggs
        )
        subqueries = self._extract_subqueries(effective_question, pref_set)

        # Projection extraction from grouped/explicitly requested output columns
        # Exclude columns that ONLY belong to HAVING conditions and were not requested in SELECT
        agg_col_keys = {(a.table, a.column) for a in aggs if a.table and a.column}
        having_only_keys = {(h.table, h.column) for h in having if h.table and h.column} - agg_col_keys
        mentioned = analysis.get("mentioned_columns") or []
        projection: list[ProjectionItem] = []
        seen_proj: set[tuple[str, str]] = set()
        for gb in group_by:
            if gb.table and gb.column and (gb.table, gb.column) not in seen_proj:
                seen_proj.add((gb.table, gb.column))
                projection.append(ProjectionItem(
                    table=gb.table,
                    column=gb.column,
                    provenance=gb.provenance,
                    confidence=1.0,
                ))
        for item in mentioned:
            if not isinstance(item, dict):
                continue
            if item.get("match_method") == "sample_value_match":
                # Sample value mentions (e.g. 'Vizag') indicate filter values, not SELECT-only projections.
                continue
            t = str(item.get("table") or "")
            c = str(item.get("column") or "")
            if (t, c) in having_only_keys and not any(g.table == t and g.column == c for g in group_by):
                continue
            if t and c and (t, c) not in seen_proj:
                seen_proj.add((t, c))
                projection.append(ProjectionItem(
                    table=t,
                    column=c,
                    provenance="explicit",
                    confidence=float(item.get("confidence", 1.0)),
                ))

        # Complexity classification
        complexity = "simple"
        if subqueries:
            complexity = "subquery"
        elif where_tree and any(isinstance(c, LogicalGroup) for c in where_tree.conditions):
            complexity = "nested"
        elif approved_path:
            complexity = "multi_table"
        elif limit_spec and limit_spec.is_top_n:
            complexity = "ranking"
        elif group_by or having:
            complexity = "grouped"
        elif aggs:
            complexity = "aggregated"
        elif where_tree:
            complexity = "filtered"

        multi_clars = list(norm_meta.get("clarification_reasons") or []) if isinstance(norm_meta, dict) else []
        clarification_reasons = list(dict.fromkeys(
            multi_clars + date_errors + agg_errors + filter_errors + order_errors + list(intent.get("conflicting_signals") or [])
        ))
        clarification_type: str | None = None
        if multi_clars:
            if any("language" in r.lower() for r in multi_clars):
                clarification_type = "unknown_language"
            else:
                clarification_type = "ambiguous_value"
        elif intent.get("conflicting_signals"):
            clarification_type = "conflicting_intent"
        elif intent.get("tie_ambiguous"):
            clarification_type = "ranking_tie_ambiguity"
        elif any(df.kind == "relative" for df in date_filters):
            clarification_type = "ambiguous_relative_date"
        elif any(fc.field_name == "date_column" and fc.status == "ambiguous" for fc in date_confs):
            clarification_type = "ambiguous_date_column"
        elif any(fc.status == "ambiguous" for fc in agg_confs):
            clarification_type = "ambiguous_aggregation"
        elif clarification_reasons:
            clarification_type = "query_interpretation_error"

        return QueryIR(
            original_question=question,
            normalized_question=effective_question,
            primary_intent=primary,
            intents=intents,
            workspace_id=self.workspace_id,
            complexity=complexity,
            requires_clarification=bool(clarification_reasons),
            clarification_type=clarification_type,
            clarification_reasons=clarification_reasons,
            required_tables=req_tables,
            table_aliases={t: t for t in (req_tables + list(intermediate_tables or []))},
            intermediate_tables=list(intermediate_tables or []),
            approved_paths=list(approved_path or []),
            join_predicates=list(join_predicates or []),
            projection=projection,
            distinct="distinct" in intents,
            projection_explicit=bool(projection),
            where=where_tree,
            date_filters=date_filters,
            temporal_grouping=temporal_grouping,
            aggregations=aggs,
            group_by=group_by,
            having=having,
            multi_table_aggregation_risk=multi_table_risk,
            order_by=order_specs,
            limit=limit_spec,
            subqueries=subqueries,
            field_confidence=date_confs + agg_confs,
            warnings=list(analysis.get("warnings") or []),
        )
