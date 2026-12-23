from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any
import unicodedata


_TELUGU_CHAR_RE = re.compile(r"[\u0C00-\u0C7F]")
_TELUGU_WORD_RE = re.compile(r"[\u0C00-\u0C7F]+")
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_'-]*")

# Unambiguous transliterated Telugu cues (distinct from standard English vocabulary).
_STRONG_TRANSLIT_WORDS: frozenset[str] = frozenset({
    "chupinchu", "chupinchandi", "chupandi", "choopinchu", "choopinchandi",
    "ivvu", "ivvandi", "teesukura", "tisukura",
    "kanna", "ekkuva", "takkuva", "thakkuva", "samanam", "madhya", "varaku",
    "unna", "unnayi", "vachina", "chesina", "konnaru", "konugolu",
    "prathi", "prati", "okko", "variga", "vaariga", "prakaram", "prakaaram",
    "entha", "enni", "mandi", "mandhi", "sagatu", "motham", "mottham",
    "garishtam", "kanishtam", "modati", "mudu", "moodu", "aidu", "ayidu",
    "nalugu", "rendu", "okati", "padi",
    "mariyu", "leda", "kadu", "kaadu", "kani", "kaani", "matrame", "maathrame",
    "vallu", "vaallu", "vallalo", "vaallalo", "vallani", "vaallani", "vallaki",
    "vatini", "vaatini", "vatilo", "vaatilo", "veetilo", "veetini",
    "veerilo", "virilo", "avi", "ivi", "avunu", "kadhu", "ledu",
    "nundi", "nunchi", "yokka", "kosam", "gurinchi", "baduluga", "badulu",
    "teesi", "teesiveyi", "teesiవేయి", "tisi",
    "adharanga", "aadharanga", "kramamlo", "kramam",
    "peru", "perlu", "vayasu", "vayassu", "jeetam", "jitham", "nagaram",
    "vibhagam", "vibhaagam", "markulu", "vidyarthulu", "ammakalu", "dhara",
    "khali", "khaliga", "grh", "groupu", "cheyi", "cheyandi",
})

# Weak/shared Latin cues that support transliterated Telugu only alongside other cues
# (to avoid misclassifying English 'to' or 'in' or literal values).
_WEAK_TRANSLIT_POSTPOSITIONS: frozenset[str] = frozenset({
    "lo", "loni", "ki", "ku", "tho", "ni", "nu", "ga", "pai",
})

_ENGLISH_STOP_AND_QUERY_WORDS: frozenset[str] = frozenset({
    "show", "list", "display", "find", "get", "give", "fetch", "select",
    "what", "which", "who", "whose", "whom", "where", "when", "how",
    "is", "are", "was", "were", "the", "a", "an", "of", "for", "from",
    "in", "on", "at", "by", "to", "with", "without", "and", "or", "not",
    "greater", "less", "more", "fewer", "above", "below", "over", "under",
    "than", "equal", "equals", "between", "among", "only", "those", "these",
    "them", "they", "their", "it", "its", "instead", "rather", "change",
    "remove", "clear", "exclude", "include", "all", "each", "every", "per",
    "average", "avg", "mean", "total", "sum", "count", "many", "much",
    "minimum", "min", "maximum", "max", "highest", "lowest", "top", "bottom",
    "sort", "sorted", "order", "ordered", "ascending", "descending", "group",
    "grouped", "having", "limit", "yes", "no", "confirm", "approve", "reject",
})

_AMBIGUOUS_SHORT_REPLIES: frozenset[str] = frozenset({
    "yes", "yeah", "yep", "no", "nope", "ok", "okay", "sure",
    "those", "these", "them", "it", "confirm", "approve", "reject",
    "అవును", "కాదు", "వాటిని", "వీటిని", "వాళ్ళని", "వీరిని",
})


@dataclass
class LanguageDetectionResult:
    """
    Structured output for Phase 7 language detection.

    Note: ``confidence`` is a deterministic heuristic score in [0.0, 1.0],
    NOT a statistically calibrated probability (``confidence_calibrated=False``).
    """

    detected_language: str  # "en" | "te" | "mixed" | "transliterated_te" | "unknown"
    script: str             # "latin" | "telugu" | "mixed" | "unknown"
    confidence: float
    confidence_calibrated: bool = False
    english_token_proportion: float = 0.0
    telugu_token_proportion: float = 0.0
    transliterated_telugu: bool = False
    evidence: list[str] = field(default_factory=list)
    needs_clarification: bool = False
    context_inherited_from: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class LanguageDetector:
    """
    Deterministic multi-signal detector for English, Telugu Unicode,
    Mixed Telugu-English, and Transliterated Telugu.
    """

    @staticmethod
    def _collect_schema_identifiers(schema: dict[str, Any] | None) -> set[str]:
        if not isinstance(schema, dict):
            return set()
        terms: set[str] = set()
        for tbl, info in schema.items():
            if not isinstance(tbl, str) or tbl.startswith("_") or not isinstance(info, dict):
                continue
            for part in re.findall(r"[A-Za-z0-9]+", tbl.casefold()):
                terms.add(part)
            for col in info.get("columns", []) or []:
                if not isinstance(col, dict):
                    continue
                cname = str(col.get("name") or "")
                for part in re.findall(r"[A-Za-z0-9]+", cname.casefold()):
                    terms.add(part)
        return terms

    def detect(
        self,
        text: str,
        previous_language: str | None = None,
        schema: dict[str, Any] | None = None,
    ) -> LanguageDetectionResult:
        raw = unicodedata.normalize("NFC", str(text or "")).strip()
        if not raw:
            return LanguageDetectionResult(
                detected_language="unknown",
                script="unknown",
                confidence=0.0,
                evidence=["Empty input text."],
                needs_clarification=True,
            )

        te_tokens = _TELUGU_WORD_RE.findall(raw)
        latin_tokens_raw = _LATIN_WORD_RE.findall(raw)
        latin_tokens = [tok.casefold() for tok in latin_tokens_raw]
        schema_terms = self._collect_schema_identifiers(schema)

        total_words = len(te_tokens) + len(latin_tokens)
        evidence: list[str] = []

        # Count English lexical words vs proper-noun/code acronyms (e.g. CSE, IT) vs translit cues
        strong_translit_hits = [t for t in latin_tokens if t in _STRONG_TRANSLIT_WORDS]
        weak_translit_hits = [t for t in latin_tokens if t in _WEAK_TRANSLIT_POSTPOSITIONS]
        english_lexical_hits = [t for t in latin_tokens if t in _ENGLISH_STOP_AND_QUERY_WORDS]
        schema_hits = [t for t in latin_tokens if t in schema_terms]

        # Pure punctuation or unparseable symbols with zero words
        if total_words == 0:
            if previous_language in {"en", "te", "mixed", "transliterated_te"} and re.fullmatch(r"[\d\s.,-]+", raw):
                return LanguageDetectionResult(
                    detected_language=previous_language,
                    script="latin",
                    confidence=0.65,
                    evidence=[f"Numeric short reply inherited conversation language '{previous_language}'."],
                    context_inherited_from=previous_language,
                )
            return LanguageDetectionResult(
                detected_language="unknown",
                script="unknown",
                confidence=0.2,
                evidence=["No recognizable English or Telugu tokens found."],
                needs_clarification=True,
            )

        # Distinguish acronyms/literal filter codes (e.g. 'CSE', 'ECE', 'Vizag') from English words
        lexical_en_or_db = [
            t for i, t in enumerate(latin_tokens)
            if t in _ENGLISH_STOP_AND_QUERY_WORDS
            or (t in schema_terms and t not in _STRONG_TRANSLIT_WORDS and t not in _WEAK_TRANSLIT_POSTPOSITIONS)
        ]

        te_count = len(te_tokens) + len(strong_translit_hits) + (
            len(weak_translit_hits) if (strong_translit_hits or len(weak_translit_hits) >= 2) else 0
        )
        en_count = len(lexical_en_or_db)
        denom = max(1, total_words)
        te_prop = round(min(1.0, te_count / denom), 4)
        en_prop = round(min(1.0, en_count / denom), 4)

        # Check short ambiguous reply first when previous_language exists
        norm_low = re.sub(r"[?.!\s]+$", "", raw.casefold()).strip()
        if norm_low in _AMBIGUOUS_SHORT_REPLIES and previous_language in {"en", "te", "mixed", "transliterated_te"}:
            script_val = "telugu" if te_tokens else "latin"
            # If user switched explicitly to Telugu Unicode word ("అవును"), use "te", else carry context cleanly
            resolved_lang = "te" if te_tokens else previous_language
            evidence.append(
                f"Short contextual reply '{raw}' resolved with conversation language '{previous_language}'."
            )
            return LanguageDetectionResult(
                detected_language=resolved_lang,
                script=script_val,
                confidence=0.82,
                english_token_proportion=en_prop,
                telugu_token_proportion=te_prop,
                transliterated_telugu=(resolved_lang == "transliterated_te"),
                evidence=evidence,
                context_inherited_from=previous_language,
            )

        # Case 1: Telugu Unicode present
        if te_tokens:
            # Filter out short uppercase acronyms/domain codes when checking code-switching English
            english_words_non_acronym = [
                raw_tok.casefold()
                for raw_tok in latin_tokens_raw
                if raw_tok.casefold() in _ENGLISH_STOP_AND_QUERY_WORDS
                or (
                    not raw_tok.isupper()
                    and raw_tok.casefold() in schema_terms
                )
                or (
                    not raw_tok.isupper()
                    and len(raw_tok) >= 3
                    and raw_tok.casefold() not in _STRONG_TRANSLIT_WORDS
                    and re.search(r"(?:ment|ents?|ers?|ies|tion|age|ary|rice|sales|marks|date|city)$", raw_tok.casefold())
                )
            ]
            # Wait: "CSE విభాగంలో..." has only "CSE" (isupper acronym) -> pure Telugu ("te")!
            # Wait: "విశాఖపట్నంలో ఉన్న customers చూపించు." has "customers" -> "mixed"!
            # What about "Visakhapatnam లో ఉన్నవి చూపించు" vs "Vizag నుండి students":
            # Check both English lexical words and lowercase/plural English DB nouns!
            has_non_trivial_english = bool(english_words_non_acronym) or (
                any(t.casefold() in schema_terms and not t.isupper() for t in latin_tokens_raw)
            )
            if has_non_trivial_english:
                evidence.append(
                    f"Telugu Unicode tokens ({len(te_tokens)}) combined with English/schema terms ({english_words_non_acronym or schema_hits})."
                )
                return LanguageDetectionResult(
                    detected_language="mixed",
                    script="mixed",
                    confidence=0.92,
                    english_token_proportion=round(len(latin_tokens) / denom, 4),
                    telugu_token_proportion=round(len(te_tokens) / denom, 4),
                    transliterated_telugu=False,
                    evidence=evidence,
                )

            evidence.append(f"Detected {len(te_tokens)} Telugu Unicode token(s).")
            return LanguageDetectionResult(
                detected_language="te",
                script="telugu",
                confidence=0.95,
                english_token_proportion=en_prop,
                telugu_token_proportion=round(len(te_tokens) / denom, 4),
                transliterated_telugu=False,
                evidence=evidence,
            )

        # Case 2: Pure Latin script — distinguish Transliterated Telugu vs English vs Unknown
        has_strong_translit = len(strong_translit_hits) >= 1
        has_postpos_cluster = len(weak_translit_hits) >= 2 or (
            len(weak_translit_hits) == 1 and len(english_lexical_hits) == 0 and len(latin_tokens) >= 2
        )

        # Guard against single English words with accidental homographs unless clearly transliterated
        if has_strong_translit or has_postpos_cluster:
            evidence.append(
                f"Transliterated Telugu cues detected: {sorted(set(strong_translit_hits + weak_translit_hits))}"
            )
            return LanguageDetectionResult(
                detected_language="transliterated_te",
                script="latin",
                confidence=0.88 if len(strong_translit_hits) >= 2 else 0.78,
                english_token_proportion=en_prop,
                telugu_token_proportion=te_prop,
                transliterated_telugu=True,
                evidence=evidence,
            )

        # Pure English check: at least one recognized English word or schema term or common vowel-consonant English morphology
        looks_like_english_phrase = bool(english_lexical_hits or schema_hits)
        if not looks_like_english_phrase:
            # Reject unrecognizable gibberish (e.g., long consonant clusters without vowels or unknown foreign text)
            ascii_words = [w for w in latin_tokens if w.isalpha()]
            impossible_words = [
                w for w in ascii_words
                if len(w) >= 4 and (
                    not re.search(r"[aeiouy]", w)
                    or re.search(r"[bcdfghjklmnpqrstvwxz]{5,}", w)
                )
            ]
            # Short 1-2 word unknown tokens with no English cue -> unknown
            if impossible_words or (len(latin_tokens) <= 2 and previous_language is None):
                return LanguageDetectionResult(
                    detected_language="unknown",
                    script="latin",
                    confidence=0.3,
                    evidence=["Could not verify recognizable English or transliterated Telugu vocabulary."],
                    needs_clarification=True,
                )

        if english_lexical_hits or schema_hits:
            evidence.append(f"English lexical/schema tokens matched ({len(english_lexical_hits)} query, {len(schema_hits)} schema).")
            return LanguageDetectionResult(
                detected_language="en",
                script="latin",
                confidence=0.93 if english_lexical_hits else 0.76,
                english_token_proportion=round(len(latin_tokens) / denom, 4),
                telugu_token_proportion=0.0,
                transliterated_telugu=False,
                evidence=evidence,
            )

        # Check previous language for short Latin follow-ups
        if previous_language in {"en", "te", "mixed", "transliterated_te"} and len(latin_tokens) <= 3:
            return LanguageDetectionResult(
                detected_language=previous_language,
                script="latin",
                confidence=0.65,
                evidence=[f"Short follow-up inherited conversation language '{previous_language}'."],
                context_inherited_from=previous_language,
            )

        # Check non-Latin foreign scripts (Devanagari, Tamil, Arabic, CJK, etc.)
        if any(ord(ch) > 127 for ch in raw):
            return LanguageDetectionResult(
                detected_language="unknown",
                script="unknown",
                confidence=0.25,
                evidence=["Unsupported non-Telugu Unicode script detected."],
                needs_clarification=True,
            )

        return LanguageDetectionResult(
            detected_language="en",
            script="latin",
            confidence=0.72,
            english_token_proportion=1.0,
            telugu_token_proportion=0.0,
            transliterated_telugu=False,
            evidence=["Defaulted recognizable Latin-script text to English."],
        )
