from __future__ import annotations

from dataclasses import asdict, dataclass, field
from functools import lru_cache
import re
from typing import Any
import unicodedata

from .language_detector import LanguageDetectionResult, LanguageDetector


_TELUGU_DIGITS = str.maketrans("౦౧౨౩౪౫౬౭౮౯", "0123456789")

_TELUGU_NUMBER_WORDS: dict[str, str] = {
    "సున్నా": "0",
    "ఒకటి": "1",
    "ఒక్క": "1",
    "రెండు": "2",
    "మూడు": "3",
    "నాలుగు": "4",
    "ఐదు": "5",
    "ఆరు": "6",
    "ఏడు": "7",
    "ఎనిమిది": "8",
    "తొమ్మిది": "9",
    "పది": "10",
    "పదిహేను": "15",
    "ఇరవై": "20",
    "ముప్పై": "30",
    "యాభై": "50",
    "వంద": "100",
    # Bounded transliterated numbers
    "okati": "1",
    "rendu": "2",
    "moodu": "3",
    "mudu": "3",
    "nalugu": "4",
    "aidu": "5",
    "ayidu": "5",
    "aru": "6",
    "edu": "7",
    "enimidi": "8",
    "tommidi": "9",
    "padi": "10",
}

# Bilingual schema term lexicon (stem/inflected Telugu & translit -> canonical English term).
# Never modifies literal DB values; maps schema-vocabulary concepts into normalized phrasing.
BILINGUAL_SCHEMA_ALIASES: dict[str, str] = {
    # Common attributes
    "పేరు": "name",
    "పేర్లు": "names",
    "పేర్ల": "names",
    "వయస్సు": "age",
    "వయసు": "age",
    "వయస్స": "age",
    "ఏళ్లు": "age",
    "జీతం": "salary",
    "జీతాలు": "salary",
    "జీతాల": "salary",
    "జీతా": "salary",
    "వేతనం": "salary",
    "నగరం": "city",
    "నగరాలు": "city",
    "నగరాల": "city",
    "నగరా": "city",
    "నగర": "city",
    "పట్టణం": "city",
    "ఊరు": "city",
    "విభాగం": "department",
    "విభాగాలు": "department",
    "విభాగాల": "department",
    "విభాగా": "department",
    "విభాగ": "department",
    "విభాగానికి": "department",
    "డిపార్ట్మెంట్": "department",
    "డిపార్ట్మెంటు": "department",
    "డిపార్ట్మెంట్లు": "department",
    "అమ్మకాలు": "sales",
    "అమ్మకాల": "sales",
    "అమ్మకా": "sales",
    "విక్రయాలు": "sales",
    "విక్రయాల": "sales",
    "తేదీ": "date",
    "తేదీలు": "date",
    "తేదీల": "date",
    "పరిమాణం": "quantity",
    "పరిమాణా": "quantity",
    "సంఖ్య": "count",
    "ధర": "price",
    "ధరలు": "price",
    "ధరల": "price",
    "వెల": "price",
    "ఖర్చు": "spent",
    "ఖర్చులు": "spent",
    "ఖర్చుల": "spent",
    "మార్కులు": "marks",
    "మార్కుల": "marks",
    "మార్కు": "marks",
    "ప్రాంతం": "region",
    "ప్రాంతాలు": "region",
    "ప్రాంతాల": "region",
    "ప్రాంతా": "region",
    "కేటగిరీ": "category",
    "వర్గం": "category",
    "స్థితి": "status",
    "ఇమెయిల్": "email",
    "ఫోన్": "phone",
    "ఐడీ": "id",
    "ఫిల్టర్": "filter",
    "ఫిల్టర్లు": "filters",
    "షరతు": "condition",
    "నియమం": "condition",
    # Common entities / tables
    "విద్యార్థి": "student",
    "విద్యార్థులు": "students",
    "విద్యార్థుల": "students",
    "విద్యార్థు": "students",
    "కస్టమర్": "customer",
    "కస్టమర్లు": "customers",
    "కస్టమర్ల": "customers",
    "వినియోగదారు": "customer",
    "వినియోగదారులు": "customers",
    "వినియోగదారుల": "customers",
    "ఉద్యోగి": "employee",
    "ఉద్యోగులు": "employees",
    "ఉద్యోగుల": "employees",
    "ఉద్యోగు": "employees",
    "ఉత్పత్తి": "product",
    "ఉత్పత్తులు": "products",
    "ఉత్పత్తుల": "products",
    "ఉత్పత్తు": "products",
    "వస్తువు": "item",
    "వస్తువులు": "items",
    "వస్తువుల": "items",
    "ఆర్డర్": "order",
    "ఆర్డర్లు": "orders",
    "ఆర్డర్ల": "orders",
    "రోగి": "patient",
    "రోగులు": "patients",
    "రోగుల": "patients",
    "రోగు": "patients",
    "ఆసుపత్రి": "hospital",
    "వార్డు": "ward",
    # Transliterated schema nouns
    "peru": "name",
    "perlu": "names",
    "vayasu": "age",
    "vayassu": "age",
    "jeetam": "salary",
    "jitham": "salary",
    "nagaram": "city",
    "vibhagam": "department",
    "vibhaagam": "department",
    "markulu": "marks",
    "vidyarthulu": "students",
    "vidyarthi": "student",
    "kustomar": "customer",
    "kustomarlu": "customers",
    "dhara": "price",
    "theedi": "date",
    "parimanam": "quantity",
    "ammakalu": "sales",
    "prantham": "region",
    "pranthalu": "region",
}

# Telugu Unicode postpositional case suffixes in longest-first order
_TE_SUFFIXES: tuple[str, ...] = (
    "లోపల",
    "నుండి",
    "నుంచి",
    "గురించి",
    "ఆధారంగా",
    "వారీగా",
    "ప్రకారం",
    "కోసం",
    "యొక్క",
    "లను",
    "లకి",
    "లకు",
    "లలో",
    "లోని",
    "లతో",
    "ల",
    "లో",
    "ని",
    "ను",
    "కి",
    "కు",
    "తో",
    "పై",
)

# Configurable literal value aliases (separated cleanly from schema labels).
CONFIGURABLE_VALUE_ALIASES: dict[str, list[str]] = {
    "VISAKHAPATNAM": ["విశాఖపట్నం", "విశాఖ", "visakhapatnam", "vizag", "విజాగ్"],
    "VIZAG": ["విజాగ్", "విశాఖ", "విశాఖపట్నం", "vizag", "visakhapatnam"],
    "HYDERABAD": ["హైదరాబాద్", "hyderabad", "hyd"],
    "VIJAYAWADA": ["విజయవాడ", "vijayawada", "bza"],
    "SRIKAKULAM": ["శ్రీకాకుళం", "srikakulam"],
    "GUNTUR": ["గుంటూరు", "guntur"],
}


def strip_telugu_case_suffix(word: str) -> tuple[str, str]:
    """Strip one trailing Telugu Unicode postposition/case suffix if cleanly separable."""
    w = unicodedata.normalize("NFC", word).replace("\u200c", "").replace("\u200d", "")
    # Protect exact Telugu grammar keywords before suffix stripping
    if w in {
        "లో", "నుండి", "నుంచి", "కి", "కు", "తో", "పై", "కోసం", "యొక్క",
        "చూపించు", "చూపించండి", "ఎక్కువ", "తక్కువ", "మరియు", "లేదా",
        "కాదు", "మధ్య", "వరకు", "సగటు", "మొత్తం", "గరిష్టం", "కనిష్టం",
        "ఎన్ని", "ఎంత", "ప్రతి", "క్రమంలో", "మొదటి", "మాత్రమే", "బదులుగా",
    }:
        return w, ""
    for suf in _TE_SUFFIXES:
        if len(w) > len(suf) + 1 and w.endswith(suf):
            stem = w[: -len(suf)]
            # Reattach vowel ending nuances cleanly when needed (e.g., విభాగానికి -> విభాగం/విభాగా)
            return stem, suf
    return w, ""


def resolve_bilingual_token(token: str, custom_aliases: dict[str, str] | None = None) -> str | None:
    """Resolve a Telugu or transliterated token (with optional case suffix) to a schema English term."""
    clean = unicodedata.normalize("NFC", str(token or "")).strip().replace("\u200c", "").replace("\u200d", "")
    if not clean:
        return None
    low = clean.casefold()
    merged = BILINGUAL_SCHEMA_ALIASES if not custom_aliases else {**BILINGUAL_SCHEMA_ALIASES, **custom_aliases}
    if low in merged:
        return merged[low]
    stem, suf = strip_telugu_case_suffix(clean)
    if suf:
        stem_low = stem.casefold()
        if stem_low in merged:
            return merged[stem_low]
        # Handle oblique stem (e.g. విభాగానికి -> విభాగ -> విభాగం; ప్రాంతాల -> ప్రాంత -> ప్రాంతం)
        if stem_low.endswith("ా"):
            cand = stem_low[:-1] + "ం"
            if cand in merged:
                return merged[cand]
        cand_m = stem_low + "ం"
        if cand_m in merged:
            return merged[cand_m]
        cand_u = stem_low + "ు"
        if cand_u in merged:
            return merged[cand_u]
        cand_lu = stem_low + "లు"
        if cand_lu in merged:
            return merged[cand_lu]
    # Also check transliterated suffixes (e.g. departmentlo -> department, markulu)
    for tsuf in ("adharanga", "aadharanga", "variga", "prakaram", "loni", "nundi", "nunchi", "lo", "ki", "ku", "tho"):
        if len(low) > len(tsuf) + 2 and low.endswith(tsuf):
            base = low[: -len(tsuf)]
            if base in merged:
                return merged[base]
    return None


@dataclass
class NormalizedMultilingualQuery:
    original_question: str
    detected_language: str
    language_detection: dict[str, Any]
    normalized_question: str
    intent_cues: list[str] = field(default_factory=list)
    preserved_entities: list[str] = field(default_factory=list)
    preserved_literals: list[Any] = field(default_factory=list)
    grammatical_relations: list[dict[str, Any]] = field(default_factory=list)
    resolved_value_candidates: list[dict[str, Any]] = field(default_factory=list)
    unresolved_terms: list[str] = field(default_factory=list)
    needs_clarification: bool = False
    clarification_reasons: list[str] = field(default_factory=list)
    confidence: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@lru_cache(maxsize=256)
def _cached_stateless_normalize(raw_text: str, lang_code: str) -> str:
    """
    Deterministic, workspace-agnostic grammatical & lexical normalization
    converting Telugu Unicode, mixed Telugu-English, and supported
    transliterated Telugu SOV clauses into clean canonical English phrasing
    suitable for QuestionAnalyzer / QueryUnderstandingEngine.

    Preserves numbers, quoted strings, dates, and uppercase/proper-noun literals.
    """
    q = unicodedata.normalize("NFC", raw_text).replace("\u200c", "").replace("\u200d", "")
    q = q.translate(_TELUGU_DIGITS)
    q = re.sub(r"[।॥]+", ".", q)
    q = re.sub(r"\s+", " ", q).strip()

    if lang_code == "en":
        return q

    # 1. Replace Telugu/translit number words with digits cleanly
    def _repl_num(match: re.Match) -> str:
        tok = match.group(0)
        return _TELUGU_NUMBER_WORDS.get(tok.casefold(), tok)

    num_alts = sorted(_TELUGU_NUMBER_WORDS.keys(), key=len, reverse=True)
    num_pat = r"(?<![\w])(?:" + "|".join(re.escape(w) for w in num_alts) + r")(?![\w])"
    q = re.sub(num_pat, _repl_num, q, flags=re.IGNORECASE | re.UNICODE)

    # 2. Structural SOV patterns (handle BEFORE token replacements so word order maps cleanly to SVO!)
    # 2a. "<X> తో పాటు <Y>" -> "<X> along with <Y>"
    q = re.sub(r"\s+తో\s+పాటు\s+", " along with ", q)

    # 2b. "<col> ఆధారంగా మొదటి <N> <entity>" / "<col> adharanga top <N> <entity>" -> "top <N> <entity> by <col>"
    def _rewrite_top_by_col(m: re.Match) -> str:
        col_raw = m.group(1).strip()
        n_val = m.group(2).strip()
        ent_raw = (m.group(3) or "").strip()
        col_en = resolve_bilingual_token(col_raw) or col_raw
        ent_en = resolve_bilingual_token(ent_raw) or ent_raw
        return f"top {n_val} {ent_en} by {col_en}".strip()

    q = re.sub(
        r"([^\s,?.!]+)\s+(?:ఆధారంగా|adharanga|aadharanga)\s+(?:మొదటి|టాప్|top|modati)\s+(\d+)\s*([^\s,?.!]*)",
        _rewrite_top_by_col,
        q,
        flags=re.IGNORECASE | re.UNICODE,
    )

    # 2c. "ప్రతి <group_col> ..." / "prathi <group_col> ki/ku ..." -> "per <col>"
    def _rewrite_per_group(m: re.Match) -> str:
        raw_g = m.group(1).strip()
        col_en = resolve_bilingual_token(raw_g) or raw_g
        return f" for each {col_en} "

    q = re.sub(
        r"(?:ప్రతి|ఒక్కో|prathi|prati|okko)\s+([^\s,?.!]+?)(?:\s+(?:కి|కు|లో|ప్రకారం|వారీగా|ki|ku|lo|prakaram|variga|vaariga))?(?=\s|$)",
        _rewrite_per_group,
        q,
        flags=re.IGNORECASE | re.UNICODE,
    )
    def _rewrite_variga(m: re.Match) -> str:
        raw_g = m.group(1).strip()
        col_en = resolve_bilingual_token(raw_g) or raw_g
        return f"grouped by {col_en}"

    q = re.sub(
        r"([^\s,?.!]+)\s+(?:వారీగా|ప్రకారం|variga|vaariga|prakaram)",
        _rewrite_variga,
        q,
        flags=re.IGNORECASE | re.UNICODE,
    )

    # 2d. Ordering: "<col> ఎక్కువ నుండి తక్కువకు" / "ఎక్కువ నుండి తక్కువకు" -> "descending" / "ascending"
    q = re.sub(r"ఎక్కువ\s+(?:నుండి|నుంచి)\s+తక్కువ(?:కు|కి)?|ekkuva\s+(?:nundi|nunchi)\s+(?:takkuvaku|thakkuvaku|takkuva)", "descending", q, flags=re.IGNORECASE)
    q = re.sub(r"తక్కువ\s+(?:నుండి|నుంచి)\s+ఎక్కువ(?:కు|కి)?|(?:takkuva|thakkuva)\s+(?:nundi|nunchi)\s+(?:ekkuvaku|ekkuva)", "ascending", q, flags=re.IGNORECASE)
    q = re.sub(r"\bక్రమంలో\b|\bkramamlo\b", "ordered", q, flags=re.IGNORECASE)

    # 2e. Top-N / Bottom-N standalone ("మొదటి 3" / "టాప్ 5" / "చివరి 5" / "modati 5")
    q = re.sub(r"(?:మొదటి|టాప్|modati)\s+(\d+)", r"top \1", q, flags=re.IGNORECASE | re.UNICODE)
    q = re.sub(r"(?:చివరి|కింది|chivari)\s+(\d+)", r"bottom \1", q, flags=re.IGNORECASE | re.UNICODE)

    # 2f. Range: "<n1> మరియు <n2> మధ్య" / "<n1> నుండి <n2> వరకు" -> "between <n1> and <n2>"
    q = re.sub(
        r"(-?\d+(?:\.\d+)?)\s+(?:మరియు|mariyu|నుండి|నుంచి|nundi|nunchi)\s+(-?\d+(?:\.\d+)?)\s+(?:మధ్య|వరకు|madhya|varaku)",
        r"between \1 and \2",
        q,
        flags=re.IGNORECASE | re.UNICODE,
    )

    # 2f2. HAVING aggregate filter in SOV order BEFORE generic numeric comparison:
    # "మొత్తం అమ్మకాలు 10000 కంటే ఎక్కువ ఉన్న ప్రాంతాలను" / "motham ammakalu 10000 kanna ekkuva unna pranthalu"
    # -> "regions where total sales is greater than 10000"
    _agg_map = {
        "సగటు": "average", "sagatu": "average", "saggatu": "average", "average": "average", "avg": "average",
        "మొత్తం": "total", "motham": "total", "mottham": "total", "total": "total", "sum": "total",
        "గరిష్టం": "maximum", "అత్యధికం": "maximum", "garishtam": "maximum", "maximum": "maximum", "max": "maximum",
        "కనిష్టం": "minimum", "అత్యల్పం": "minimum", "kanishtam": "minimum", "minimum": "minimum", "min": "minimum",
    }
    _comp_having = [
        (r"కంటే\s+ఎక్కువ\s+లేదా\s+సమానం|kanna\s+ekkuva\s+leda\s+samanam", "greater than or equal to"),
        (r"కంటే\s+తక్కువ\s+లేదా\s+సమానం|kanna\s+(?:takkuva|thakkuva)\s+leda\s+samanam", "less than or equal to"),
        (r"కంటే\s+ఎక్కువ|కంటే\s+పెద్ద|మించి|kanna\s+ekkuva", "greater than"),
        (r"కంటే\s+తక్కువ|కంటే\s+చిన్న|kanna\s+(?:takkuva|thakkuva)", "less than"),
    ]
    _agg_alts = "|".join(re.escape(k) for k in sorted(_agg_map, key=len, reverse=True))
    for te_op, en_op in _comp_having:
        pat_having = (
            rf"(?<![A-Za-z0-9_\u0C00-\u0C7F])({_agg_alts})\s+([^\s,?.!]+)\s+"
            rf"(-?\d[\d,]*(?:\.\d+)?)\s*(?:{te_op})\s*(?:ఉన్న|వచ్చిన|చేసిన|unna|vachina)?\s*([^\s,?.!]+)"
        )
        def _repl_having(m: re.Match, op_txt: str = en_op) -> str:
            agg_raw = m.group(1).strip()
            acol_raw = m.group(2).strip()
            num_s = m.group(3).replace(",", "")
            gcol_raw = m.group(4).strip()
            agg_en = _agg_map.get(agg_raw.casefold(), agg_raw)
            acol_en = resolve_bilingual_token(acol_raw) or acol_raw
            gcol_en = resolve_bilingual_token(gcol_raw) or gcol_raw
            return f"{gcol_en} where {agg_en} {acol_en} is {op_txt} {num_s}"
        q = re.sub(pat_having, _repl_having, q, flags=re.IGNORECASE | re.UNICODE)

    # 2g. Numeric comparisons in SOV order:
    # "<n> కంటే ఎక్కువ [లేదా సమానం] <col>" -> "<col> greater than [or equal to] <n>"
    # Also "<n> kanna ekkuva <col>" / "<col> <n> కంటే ఎక్కువ"
    comp_map = [
        (r"కంటే\s+ఎక్కువ\s+లేదా\s+సమానం|kanna\s+ekkuva\s+leda\s+samanam|కనీసం|kanisam", "greater than or equal to"),
        (r"కంటే\s+తక్కువ\s+లేదా\s+సమానం|kanna\s+(?:takkuva|thakkuva)\s+leda\s+samanam|గరిష్టంగా", "less than or equal to"),
        (r"కంటే\s+ఎక్కువ|కంటే\s+పెద్ద|మించి|kanna\s+ekkuva", "greater than"),
        (r"కంటే\s+తక్కువ|కంటే\s+చిన్న|kanna\s+(?:takkuva|thakkuva)", "less than"),
        (r"సమానం\s+కాదు|samanam\s+kadu", "not equal to"),
        (r"సమానంగా|సమానం|samanam", "equal to"),
    ]
    for te_op, en_op in comp_map:
        # Pattern: "<num> [year-word] <te_op> [unna/vachina] <col>"
        pat_num_op_col = (
            rf"(-?\d[\d,]*(?:\.\d+)?)\s*(?:సంవత్సరాల|సంవత్సరం|ఏళ్లు|ఏళ్ల)?\s*"
            rf"(?:{te_op})\s*(?:ఉన్న|వచ్చిన|చేసిన|unna|vachina|chesina)?\s*([^\s,?.!]+)"
        )
        def _repl_cmp1(m: re.Match, op_txt: str = en_op) -> str:
            num_s = m.group(1).replace(",", "")
            raw_c = m.group(2).strip()
            col_c = resolve_bilingual_token(raw_c) or raw_c
            return f"{col_c} {op_txt} {num_s}"
        q = re.sub(pat_num_op_col, _repl_cmp1, q, flags=re.IGNORECASE | re.UNICODE)

        # Pattern: "<col> <num> <te_op>" or "<num> <te_op>"
        pat_num_op = rf"(-?\d[\d,]*(?:\.\d+)?)\s*(?:సంవత్సరాల|సంవత్సరం|ఏళ్లు|ఏళ్ల)?\s*(?:{te_op})"
        q = re.sub(pat_num_op, lambda m, op_txt=en_op: f"{op_txt} {m.group(1).replace(',', '')}", q, flags=re.IGNORECASE | re.UNICODE)

    # 2h. SOV Value + Column-with-locative ("CSE విభాగంలో" -> "in department CSE")
    def _rewrite_sov_val_col(m: re.Match) -> str:
        val_tok = m.group(1).strip()
        col_tok = m.group(2).strip()
        col_en = resolve_bilingual_token(col_tok) or col_tok
        return f"in {col_en} {val_tok}"

    q = re.sub(
        r"([A-Za-z0-9_'-]+)\s+(విభాగంలో|విభాగం\s*లో|నగరంలో|నగరం\s*లో|ప్రాంతంలో|ప్రాంతం\s*లో|డిపార్ట్మెంట్\s*లో|vibhagamlo|vibhagam\s*lo|nagaramlo|nagaram\s*lo|pranthamlo)",
        _rewrite_sov_val_col,
        q,
        flags=re.IGNORECASE | re.UNICODE,
    )

    # 2h1. SOV two-argument filter replacement ("CSE బదులుగా ECE చూపించు" / "CSE కాకుండా ECE" / "X baduluga Y")
    # Rewrites to clean canonical "instead of <OLD>, show <NEW>" while keeping single-arg "దానికి బదులుగా" intact.
    def _rewrite_sov_replace(m: re.Match) -> str:
        old_tok = m.group(1).strip()
        new_tok = m.group(2).strip()
        if old_tok in {"దానికి", "దీనికి", "daniki", "diniki"}:
            return f"instead {new_tok}"
        return f"instead of {old_tok}, show {new_tok}"

    q = re.sub(
        r"(?<![A-Za-z0-9_\u0C00-\u0C7F])([^\s,?.!]+)\s+(?:బదులుగా|బదులు|కాకుండా|baduluga|badulu|kakunda)\s+(?!చూపించు|చూపించండి|chupinchu|chupinchandi)([^\s,?.!]+)",
        _rewrite_sov_replace,
        q,
        flags=re.IGNORECASE | re.UNICODE,
    )
    q = re.sub(r"\s+(?:చూపించు|చూపించండి|chupinchu|chupinchandi)\b", "", q, flags=re.IGNORECASE | re.UNICODE) if "instead of " in q else q

    # 2h2. OR / AND value pairs: "<X> లేదా <Y>" / "<X> leda <Y>" -> "<X> or <Y>"
    q = re.sub(r"\s+(?:లేదా|leda)\s+", " or ", q, flags=re.IGNORECASE | re.UNICODE)
    q = re.sub(r"\s+(?:మరియు|mariyu)\s+", " and ", q, flags=re.IGNORECASE | re.UNICODE)

    # 2i. Phrase-level Telugu / Translit aggregations & retrieval phrases
    _WB_L = r"(?<![A-Za-z0-9_\u0C00-\u0C7F])"
    _WB_R = r"(?![A-Za-z0-9_\u0C00-\u0C7F])"
    phrase_subs = [
        (r"ఖాళీగా\s+లేని|khali\s+kadu|khaliga\s+leni", "is not null"),
        (r"ఖాళీగా\s+ఉన్న|ఖాళీగా|khali|khaliga", "is null"),
        (r"కొనుగోలు\s+చేసిన|కొన్న|konugolu\s+chesina|konnaru", "purchased"),
        (r"ఎంత\s+మంది|ఎన్ని|enni|entha\s+mandi|entha\s+mandhi", "how many"),
        (r"సగటు\s+ఎంత|సగటు", "average"),
        (r"మొత్తం\s+ఎంత|మొత్తం", "total"),
        (r"గరిష్టం|అత్యధికం|garishtam", "maximum"),
        (r"కనిష్టం|అత్యల్పం|kanishtam", "minimum"),
        (r"sagatu|saggatu", "average"),
        (r"motham|mottham", "total"),
        (rf"{_WB_L}ఎంత(?:\s+ఉంది)?\s*(?=[?.!]|$)", ""),
        (rf"{_WB_L}entha{_WB_R}", "what is"),
        (r"జాబితా\s+చూపించు|వివరాలు\s+చూపించు", "show"),
        (r"చూపించండి|చూపించు|తీసుకురా|ఇవ్వు", "show"),
        (rf"{_WB_L}(?:chupinchandi|chupinchu|chupandi|choopinchu|ivvandi|ivvu){_WB_R}", "show"),
        (rf"{_WB_L}(?:ప్రత్యేకమైన|pratyekamaina){_WB_R}", "distinct"),
        (rf"{_WB_L}(?:మాత్రమే|matrame|maathrame){_WB_R}", "only"),
        (rf"{_WB_L}(?:కాదు|కాని|మినహా|లేని|kadu|kaadu|kakunda){_WB_R}", "not"),
        (rf"{_WB_L}(?:యొక్క|yokka){_WB_R}", "of"),
        (rf"{_WB_L}(?:ఉన్న|వచ్చిన|చేసిన|వెచ్చించిన|ఖర్చు\s+చేసిన|unna|unnayi|vachina|chesina|spend\s+chesina){_WB_R}", "with"),
        (rf"{_WB_L}(?:వాళ్ళను|వాళ్ళు|వాటిని){_WB_R}", "them"),
        (rf"{_WB_L}(?:వీరిలో|వారిలో){_WB_R}", "among them"),
        (rf"{_WB_L}(?:vallalo|vaallalo|veerilo|virilo){_WB_R}", "among them"),
        (rf"{_WB_L}(?:vallani|vaallani|vatini|vaatini|vallu|vaallu){_WB_R}", "them"),
        (rf"{_WB_L}(?:బదులుగా|బదులు|baduluga|badulu){_WB_R}", "instead"),
        (rf"{_WB_L}(?:తీసివేయి|తొలగించు|teesiveyi|tisi|teesi){_WB_R}", "remove"),
        (rf"{_WB_L}(?:లో|నుండి|నుంచి|lo|loni|nundi|nunchi){_WB_R}", "in"),
        (rf"{_WB_L}(?:కి|కు|తో|ki|ku|tho){_WB_R}", "for"),
    ]
    for pat, repl in phrase_subs:
        q = re.sub(pat, repl, q, flags=re.IGNORECASE | re.UNICODE)

    # 3. Token-level schema alias resolution (leaves database literal values intact)
    out_tokens: list[str] = []
    for tok in q.split(" "):
        # Strip trailing punctuation cleanly for lookup then restore
        m_punc = re.match(r"^([^\w\u0C00-\u0C7F]*)(.+?)([?.!,;:]*)$", tok)
        if not m_punc:
            out_tokens.append(tok)
            continue
        lead_p, core, trail_p = m_punc.groups()
        # Preserve quoted literals verbatim
        if (lead_p in {"'", '"'} or trail_p in {"'", '"'}):
            out_tokens.append(tok)
            continue
        mapped = resolve_bilingual_token(core)
        if mapped:
            # Handle case-suffix semantic preposition if informative
            _, suf = strip_telugu_case_suffix(core)
            if suf in {"లో", "నుండి", "నుంచి"}:
                out_tokens.append(f"{lead_p}in {mapped}{trail_p}")
            elif suf in {"కి", "కు", "కోసం"}:
                out_tokens.append(f"{lead_p}for {mapped}{trail_p}")
            elif suf in {"తో"}:
                out_tokens.append(f"{lead_p}with {mapped}{trail_p}")
            else:
                out_tokens.append(f"{lead_p}{mapped}{trail_p}")
        else:
            out_tokens.append(tok)

    normalized = re.sub(r"\s+", " ", " ".join(out_tokens)).strip()
    # Clean redundant connectors produced by SOV-to-SVO translation (e.g. "in CSE in department")
    normalized = re.sub(r"\b([A-Za-z0-9_]+)\s+or\s+([A-Za-z0-9_]+)\s+students\b", r"students in \1 or \2", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\b(in|for|with)\s+\1\b", r"\1", normalized, flags=re.IGNORECASE)
    # Move leading English question words or "show"/"remove" smoothly if Telugu placed verb at end ("... students show.")
    m_end_show = re.match(r"^(.+?)\s+\b(show|remove)\s*([?.!]*)$", normalized, re.IGNORECASE)
    if m_end_show and not re.match(r"^(?:show|list|what|how|find|get|remove|clear)\b", m_end_show.group(1), re.IGNORECASE):
        body = m_end_show.group(1).strip()
        verb = m_end_show.group(2).lower()
        punc = m_end_show.group(3)
        normalized = f"{verb} {body}{punc}"
    normalized = re.sub(r"\s+([?.!,])", r"\1", normalized).strip()
    return normalized


class MultilingualNormalizer:
    """
    Normalizes English, Telugu Unicode, mixed Telugu-English, and supported
    transliterated Telugu queries into a language-neutral representation
    for downstream IntentClassifier, SemanticColumnLinker, and QueryUnderstandingEngine.
    """

    def __init__(self, detector: LanguageDetector | None = None):
        self.detector = detector or LanguageDetector()

    def _resolve_candidate_filter_values(
        self,
        raw_question: str,
        schema: dict[str, Any] | None,
        custom_value_aliases: dict[str, list[str]] | None = None,
    ) -> tuple[list[Any], list[dict[str, Any]], list[str]]:
        """
        Task H: Keep linguistic normalization separate from DB value selection.
        Preserves exact literal text, inspects bounded candidate values in schema,
        distinguishes exact vs alias matches, and flags multi-candidate ambiguity.
        """
        preserved_literals: list[Any] = []
        candidates_info: list[dict[str, Any]] = []
        clarification_reasons: list[str] = []

        # Collect numeric and quoted literals
        for m in re.finditer(r"'([^']+)'|\"([^\"]+)\"|(-?\d+(?:\.\d+)?)", raw_question):
            lit = m.group(1) or m.group(2) or m.group(3)
            if lit is not None and lit not in preserved_literals:
                preserved_literals.append(lit)

        if not isinstance(schema, dict):
            return preserved_literals, candidates_info, clarification_reasons

        alias_map = {**CONFIGURABLE_VALUE_ALIASES, **(custom_value_aliases or {})}
        q_nfc = unicodedata.normalize("NFC", raw_question).replace("\u200c", "").replace("\u200d", "")
        q_low = q_nfc.casefold()

        for tbl, info in schema.items():
            if not isinstance(tbl, str) or tbl.startswith("_") or not isinstance(info, dict):
                continue
            for col in info.get("columns", []) or []:
                if not isinstance(col, dict) or not col.get("name"):
                    continue
                cname = str(col["name"])
                samples = [str(s).strip() for s in (col.get("sample_values") or []) if s is not None and str(s).strip()]
                if not samples:
                    continue

                # Find exact sample matches first
                for sv in samples:
                    sv_low = sv.casefold()
                    if len(sv_low) < 2 or sv_low.isdigit():
                        continue
                    if re.search(rf"(?<![a-z0-9_]){re.escape(sv_low)}(?![a-z0-9_])", q_low):
                        if sv not in preserved_literals:
                            preserved_literals.append(sv)
                        candidates_info.append({
                            "table": tbl,
                            "column": cname,
                            "user_text": sv,
                            "matched_value": sv,
                            "match_kind": "exact",
                        })

                # Check configurable aliases where user wrote Telugu/short form (e.g. విజాగ్ vs Visakhapatnam / Visakhapatnam Rural)
                raw_tokens = re.findall(r"[A-Za-z0-9_'-]+|[\u0C00-\u0C7F]+", q_nfc)
                stemmed_tokens = [strip_telugu_case_suffix(t) for t in raw_tokens]
                for key, alias_list in alias_map.items():
                    matched_alias: str | None = None
                    matched_surface: str | None = None
                    matched_suf: str = ""
                    alias_set = {a.casefold(): a for a in alias_list if a}
                    # 1) Check token + suffix stems (handles విశాఖపట్నంలో -> stem విశాఖపట్నం)
                    for orig_tok, (st_tok, suf_tok) in zip(raw_tokens, stemmed_tokens):
                        if st_tok.casefold() in alias_set:
                            matched_alias = st_tok
                            matched_surface = orig_tok
                            matched_suf = suf_tok
                            break
                        if orig_tok.casefold() in alias_set:
                            matched_alias = orig_tok
                            matched_surface = orig_tok
                            matched_suf = ""
                            break
                    # 2) Fallback substring boundary match
                    if not matched_alias:
                        matched_alias = next(
                            (
                                a
                                for a in alias_list
                                if a and re.search(rf"(?<![A-Za-z0-9_\u0C00-\u0C7F]){re.escape(a.casefold())}(?![A-Za-z0-9_\u0C00-\u0C7F])", q_low, re.UNICODE)
                            ),
                            None,
                        )
                        matched_surface = matched_alias
                    if not matched_alias:
                        continue
                    # Inspect how many distinct schema sample values match this alias cluster cleanly
                    cluster = {key.casefold()} | {a.casefold() for a in alias_list}
                    matching_samples = [
                        sv for sv in samples
                        if sv.casefold() in cluster or any(c in sv.casefold() for c in cluster if len(c) >= 5)
                    ]
                    if len(matching_samples) == 1:
                        sv = matching_samples[0]
                        if not any(c["table"] == tbl and c["column"] == cname and c["matched_value"] == sv for c in candidates_info):
                            candidates_info.append({
                                "table": tbl,
                                "column": cname,
                                "user_text": matched_alias,
                                "surface_text": matched_surface or matched_alias,
                                "case_suffix": matched_suf,
                                "matched_value": sv,
                                "match_kind": "configurable_alias",
                            })
                    elif len(matching_samples) > 1:
                        # Task H: If multiple candidate DB values (e.g., Visakhapatnam & Visakhapatnam Rural) match,
                        # request clarification unless exact value was supplied!
                        exact_hit = any(sv.casefold() == matched_alias.casefold() for sv in matching_samples)
                        if not exact_hit:
                            clarification_reasons.append(
                                f"Value '{matched_alias}' matches multiple candidates in {tbl}.{cname}: "
                                f"{', '.join(matching_samples)}."
                            )

        return preserved_literals, candidates_info, clarification_reasons

    def normalize(
        self,
        question: str,
        schema: dict[str, Any] | None = None,
        previous_language: str | None = None,
        custom_value_aliases: dict[str, list[str]] | None = None,
    ) -> NormalizedMultilingualQuery:
        raw = str(question or "")
        detection: LanguageDetectionResult = self.detector.detect(
            raw,
            previous_language=previous_language,
            schema=schema,
        )

        # Protect exact non-translated schema literals from alteration while normalizing grammatical cues
        normalized = _cached_stateless_normalize(raw.strip(), detection.detected_language)

        preserved_literals, val_candidates, clar_reasons = self._resolve_candidate_filter_values(
            raw,
            schema=schema,
            custom_value_aliases=custom_value_aliases,
        )

        # If a Telugu city alias resolved cleanly to ONE verified DB sample value
        # (and is NOT already literally present in normalized), substitute candidate for downstream linker
        # while preserving original_question & exact literal record!
        norm_with_vals = normalized
        for vc in val_candidates:
            if vc["match_kind"] == "configurable_alias":
                m_val = str(vc["matched_value"])
                surf = str(vc.get("surface_text") or vc["user_text"])
                suf = str(vc.get("case_suffix") or "")
                repl_val = f"in {m_val}" if suf in {"లో", "నుండి", "నుంచి"} else m_val
                surf_pat = rf"(?<![A-Za-z0-9_\u0C00-\u0C7F]){re.escape(surf)}(?![A-Za-z0-9_\u0C00-\u0C7F])"
                if re.search(surf_pat, norm_with_vals, flags=re.IGNORECASE | re.UNICODE):
                    norm_with_vals = re.sub(
                        surf_pat,
                        repl_val,
                        norm_with_vals,
                        flags=re.IGNORECASE | re.UNICODE,
                    )
                else:
                    u_txt = re.escape(vc["user_text"])
                    norm_with_vals = re.sub(
                        rf"(?<![A-Za-z0-9_\u0C00-\u0C7F]){u_txt}(?![A-Za-z0-9_\u0C00-\u0C7F])",
                        m_val,
                        norm_with_vals,
                        flags=re.IGNORECASE | re.UNICODE,
                    )

        # Clean up any doubled "in in" or trailing "... show" left over after alias replacement
        norm_with_vals = re.sub(r"\b(in|for|with)\s+\1\b", r"\1", norm_with_vals, flags=re.IGNORECASE)
        m_end_show = re.match(r"^(.+?)\s+\bshow\s*([?.!]*)$", norm_with_vals, re.IGNORECASE)
        if m_end_show and not re.match(r"^(?:show|list|what|how|find|get)\b", m_end_show.group(1), re.IGNORECASE):
            norm_with_vals = f"show {m_end_show.group(1).strip()}{m_end_show.group(2)}"

        if detection.needs_clarification and not clar_reasons:
            clar_reasons.append(
                f"Unable to identify language reliably for '{raw.strip()}'. Please ask in English or Telugu."
            )

        # Extract language-neutral grammatical relations & intent cues
        cues: list[str] = []
        norm_low = norm_with_vals.casefold()
        for cue, pat in (
            ("retrieve", r"\b(?:show|list|display|give)\b"),
            ("filter", r"\b(?:in|for|with|greater than|less than|equal to|between|or|and|not)\b"),
            ("count", r"\b(?:how many|count)\b"),
            ("average", r"\baverage\b"),
            ("sum", r"\btotal\b"),
            ("minimum", r"\bminimum\b"),
            ("maximum", r"\bmaximum\b"),
            ("group", r"\b(?:for each|grouped by)\b"),
            ("ranking", r"\b(?:top|bottom)\s+\d+\b"),
            ("sort", r"\b(?:ascending|descending|ordered)\b"),
        ):
            if re.search(pat, norm_low):
                cues.append(cue)

        # Check remaining unrecognized Telugu Unicode words (excluding already-matched literal values)
        matched_user_lits = {str(vc["user_text"]).casefold() for vc in val_candidates}
        rem_te = [
            tok for tok in re.findall(r"[\u0C00-\u0C7F]+", norm_with_vals)
            if tok.casefold() not in matched_user_lits
        ]

        return NormalizedMultilingualQuery(
            original_question=raw.strip(),
            detected_language=detection.detected_language,
            language_detection=detection.to_dict(),
            normalized_question=norm_with_vals,
            intent_cues=cues,
            preserved_entities=[
                vc["table"] for vc in val_candidates if vc.get("table")
            ],
            preserved_literals=preserved_literals,
            grammatical_relations=val_candidates,
            resolved_value_candidates=val_candidates,
            unresolved_terms=rem_te,
            needs_clarification=bool(detection.needs_clarification or clar_reasons),
            clarification_reasons=clar_reasons,
            confidence=detection.confidence,
        )
