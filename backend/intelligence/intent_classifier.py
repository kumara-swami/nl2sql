from __future__ import annotations

import re
from typing import Any


_NUMBER_WORDS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "twenty five": 25,
    "thirty": 30,
    "fifty": 50,
    "hundred": 100,
}


def extract_number_word_or_digit(token: str) -> int | None:
    t = str(token or "").strip().casefold()
    if not t:
        return None
    if t.isdigit():
        return int(t)
    return _NUMBER_WORDS.get(t)


class IntentClassifier:
    """
    Explainable, CPU-friendly query intent classifier distinguishing retrieval,
    filtering, complex logical operators, date expressions, scalar aggregations,
    grouped aggregations, HAVING, Top-N/Bottom-N ranking, sorting, and subqueries.

    Does not generate SQL; produces structured signals + conflicts for QuestionAnalyzer,
    QueryUnderstanding, and QueryPlanner.
    """

    _NUM_TOK = (
        r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|"
        r"eleven|twelve|fifteen|twenty|thirty|fifty)"
    )

    PATTERNS = {
        "count": [
            r"\bhow many\b",
            r"\bcount\b",
            r"\bnumber of\b",
            r"(?<![A-Za-z0-9_\u0C00-\u0C7F])(?:ఎంత\s+మంది|ఎన్ని|entha\s+mandhi|entha\s+mandi|enni)(?![A-Za-z0-9_\u0C00-\u0C7F])",
        ],
        "average": [
            r"\baverage\b",
            r"\bavg\b",
            r"\bmean\b",
            r"(?<![A-Za-z0-9_\u0C00-\u0C7F])(?:సగటు|sagatu|saggatu)(?![A-Za-z0-9_\u0C00-\u0C7F])",
        ],
        "sum": [
            r"\btotal\b",
            r"\bsum\b",
            r"\bsummation\b",
            r"\bcombined\b",
            r"(?<![A-Za-z0-9_\u0C00-\u0C7F])(?:మొత్తం|motham|mottham)(?![A-Za-z0-9_\u0C00-\u0C7F])",
        ],
        "minimum": [
            r"\bminimum\b",
            r"\bmin\b",
            r"\bsmallest\b",
            r"\blowest\b",
            r"\bcheapest\b",
            r"(?<![A-Za-z0-9_\u0C00-\u0C7F])(?:కనిష్టం|అత్యల్పం|kanishtam)(?![A-Za-z0-9_\u0C00-\u0C7F])",
        ],
        "maximum": [
            r"\bmaximum\b",
            r"\bmax\b",
            r"\blargest\b",
            r"\bhighest\b",
            r"\bgreatest\b",
            r"\bmost expensive\b",
            r"\bhighest[- ]paid\b",
            r"(?<![A-Za-z0-9_\u0C00-\u0C7F])(?:గరిష్టం|అత్యధికం|garishtam)(?![A-Za-z0-9_\u0C00-\u0C7F])",
        ],
        "group": [
            r"\bgroup(?:ed)? by\b",
            r"\bfor each\b",
            r"\beach\b",
            r"\bper\b",
            r"(?<![A-Za-z0-9_\u0C00-\u0C7F])(?:ప్రతి|ఒక్కో|వారీగా|ప్రకారం|prathi|prati|variga|vaariga|prakaram)(?![A-Za-z0-9_\u0C00-\u0C7F])",
        ],
        "having": [
            r"\bhaving\b",
            r"\b(?:where|whose)\s+(?:the\s+)?(?:average|avg|total|sum|count|number of|minimum|min|maximum|max)\b",
            r"\b(?:average|avg|total|sum|count|min|max)\s+(?:is|are|exceeds?|above|over|greater than|more than|below|under|less than|at least|at most)\b",
        ],
        "sort": [
            r"\bsort(?:ed)?\b",
            r"\border(?:ed)?\s+by\b",
            r"\bin\s+(?:ascending|descending)\s+order\b",
            r"\barrange\b",
            r"\bascending\b",
            r"\bdescending\b",
            r"\bhighest first\b",
            r"\blowest first\b",
            r"\branked?\s+by\b",
            r"(?<![A-Za-z0-9_\u0C00-\u0C7F])(?:క్రమంలో|kramamlo|ఎక్కువ\s+నుండి\s+తక్కువ|తక్కువ\s+నుండి\s+ఎక్కువ)(?![A-Za-z0-9_\u0C00-\u0C7F])",
        ],
        "ranking": [
            rf"\b(?:top|bottom|first|last)\s+{_NUM_TOK}\b",
            rf"\b(?:highest|lowest|largest|smallest|most expensive|cheapest|best|worst)\s+{_NUM_TOK}\b",
            rf"\b{_NUM_TOK}\s+(?:most expensive|cheapest|highest[- ]paid|lowest[- ]paid|highest|lowest|largest|smallest|top|best)\b",
            r"\branked?\s+by\b",
            r"(?<![A-Za-z0-9_\u0C00-\u0C7F])(?:మొదటి|టాప్|చివరి|modati)\s+(?:\d+|ఒకటి|రెండు|మూడు|నాలుగు|ఐదు|ఆరు|ఏడు|ఎనిమిది|తొమ్మిది|పది|okati|rendu|moodu|mudu|nalugu|aidu|ayidu|padi)(?![A-Za-z0-9_\u0C00-\u0C7F])",
        ],
        "filter": [
            r"\bwhere\b",
            r"\bwhose\b",
            r"\bwith\b",
            r"\bwithout\b",
            r"\bfrom\b",
            r"\bolder than\b",
            r"\byounger than\b",
            r"\bgreater than\b",
            r"\bmore than\b",
            r"\bless than\b",
            r"\bfewer than\b",
            r"\babove\b",
            r"\bbelow\b",
            r"\bexceeds?\b",
            r"\bbetween\b",
            r"\bcontaining\b",
            r"\bstarts with\b",
            r"\bends with\b",
            r"\bis null\b",
            r"\bis not null\b",
            r"\bsuch as\b",
            r"కంటే ఎక్కువ",
            r"కంటే తక్కువ",
            r"నుండి",
        ],
        "range": [r"\bbetween\b.+\band\b"],
        "in_list": [
            r"\b(?:in|from)\s+(?:[a-z0-9_'\"]+\s*,\s*)+(?:or|and)?\s*[a-z0-9_'\"]+",
            r"\b(?:either|not\s+in)\b",
        ],
        "pattern_match": [
            r"\bcontaining\b",
            r"\bcontains\b",
            r"\blike\b",
            r"\bstarts with\b",
            r"\bstarting with\b",
            r"\bends with\b",
            r"\bending with\b",
            r"\bmatching pattern\b",
        ],
        "null_check": [
            r"\bwithout\b",
            r"\bmissing\b",
            r"\bno assigned\b",
            r"\bis null\b",
            r"\bis not null\b",
            r"\bknown\b",
            r"\bnot empty\b",
            r"\bunassigned\b",
        ],
        "date_filter": [
            rf"\b(?:before|after|since|until|placed on|hired before|hired after|created in|placed between)\b.*\b(?:\d{{4}}[-/]\d{{1,2}}|\d{{1,2}}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|(?:january|february|march|april|may|june|july|august|september|october|november|december))",
            r"\bbetween\s+(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}\s+(?:january|february|march|april|may|june|july|august|september|october|november|december)|(?:january|february|march|april|may|june|july|august|september|october|november|december))",
            r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{4}\b",
            r"\b\d{4}-\d{2}-\d{2}\b",
            r"\b(?:in|from)\s+(?:year\s+)?(?:19|20)\d{2}\b",
            r"\bgrouped?\s+by\s+(?:month|year|day)\b",
            r"\bby\s+(?:month|year)\b",
        ],
        "nested_logic": [
            r"\bwho\b.+\b(?:and|or)\b",
            r"\b(?:and|or)\b.+\bwho\b",
            r"\band\b.+\bor\b",
            r"\bor\b.+\band\b",
            r"\([^)]*\b(?:and|or)\b[^)]*\)",
        ],
        "subquery": [
            r"\b(?:higher|greater|more|less|lower|above|below|exceeds?)\s+than\s+(?:the\s+)?(?:overall\s+)?(?:average|avg|minimum|min|maximum|max)\b",
            r"\bat least one\b",
            r"\bhave placed\b",
            r"\bhave never\b",
            r"\bnever placed\b",
            r"\bwith no\b",
            r"\bexists\b",
            r"\bnot exists\b",
            r"\busing cte\b",
            r"\bwith cte\b",
        ],
        "join": [
            r"\bjoin\b",
            r"\bacross\b",
            r"\balong with\b",
            r"\bfrom both\b",
            r"\brelated tables\b",
            r"\bpurchased\b",
            r"తో పాటు",
        ],
        "distinct": [r"\bdistinct\b", r"\bunique\b", r"\bdifferent\b", r"ప్రత్యేకమైన"],
        "comparison": [r"\bcompare\b", r"\bcomparison\b", r"\bversus\b", r"\bvs\.?\b"],
    }

    def _extract_ranking_details(self, q: str) -> tuple[int | None, str | None, list[str]]:
        signals: list[str] = []
        limit_val: int | None = None
        direction: str | None = None

        top_patterns = [
            rf"\b(top|bottom|first|last)\s+({self._NUM_TOK})\b",
            rf"\b(highest|lowest|largest|smallest|most expensive|cheapest|best|worst)\s+({self._NUM_TOK})\b",
            rf"\b({self._NUM_TOK})\s+(most expensive|cheapest|highest[- ]paid|lowest[- ]paid|highest|lowest|largest|smallest|top|best)\b",
        ]
        for pat in top_patterns:
            m = re.search(pat, q, re.IGNORECASE)
            if not m:
                continue
            g1, g2 = m.group(1), m.group(2)
            num1 = extract_number_word_or_digit(g1)
            num2 = extract_number_word_or_digit(g2)
            if num2 is not None:
                limit_val = num2
                cue = g1.casefold()
            elif num1 is not None:
                limit_val = num1
                cue = g2.casefold()
            else:
                continue
            signals.append(m.group(0))
            if any(w in cue for w in ("bottom", "lowest", "smallest", "cheapest", "worst", "last")):
                direction = "ASC"
            else:
                direction = "DESC"
            break

        if limit_val is None:
            m_neg = re.search(r"\b(?:top|bottom|first|last)\s+(-\d+|0)\b", q, re.IGNORECASE)
            if m_neg:
                limit_val = int(m_neg.group(1))
                signals.append(m_neg.group(0))

        return limit_val, direction, signals

    def classify(self, question: str) -> dict[str, Any]:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("Question cannot be empty.")
        q = re.sub(r"\s+", " ", question).strip()

        matched: dict[str, list[str]] = {}
        for name, patterns in self.PATTERNS.items():
            hits = [p for p in patterns if re.search(p, q, re.IGNORECASE)]
            if hits:
                matched[name] = hits

        limit_hint, rank_dir, rank_signals = self._extract_ranking_details(q)
        if rank_signals and "ranking" not in matched:
            matched["ranking"] = rank_signals

        # Distinguish Top-N/Bottom-N ranking from scalar MAX/MIN carefully!
        # Example: "Show the top 5 highest-paid employees" -> ranking (ORDER BY salary DESC LIMIT 5),
        # NOT scalar MAX(salary).
        # Example: "Show the top 3 products by total sales" -> grouped ranking (SUM + GROUP BY + ranking),
        # NOT scalar MAX.
        # Example: "Find the maximum product price" -> scalar maximum.
        # Example: "Show highest salary of each department" -> grouped maximum.
        explicit_scalar_agg = bool(re.search(r"\b(?:maximum|minimum|max|min)\b", q, re.I))
        conflicting_signals: list[str] = []

        if "ranking" in matched and limit_hint is not None:
            if explicit_scalar_agg:
                conflicting_signals.append(
                    "Question mixes Top-N ranking cue with explicit scalar 'maximum'/'minimum' keyword."
                )
            else:
                # Ranking phrase ("five most expensive", "top 5 highest-paid", "lowest 3 prices")
                # should not masquerade as scalar MAX/MIN unless grouped explicitly without Top-N count.
                matched.pop("maximum", None)
                matched.pop("minimum", None)

        # Also avoid misclassifying "total sales" inside "top 3 products by total sales" vs scalar sum:
        # keep "sum" when "total" appears (needed for grouped ranking SUM(sales)!),
        # while primary_intent should reflect ranking when ranking is requested!
        if "ranking" in matched and "sort" not in matched:
            matched["sort"] = ["ranking_order"]

        # Avoid misclassifying "in order to" as sort unless explicit ordering keyword matches
        if "sort" in matched and re.search(r"\bin order to\b", q, re.I) and not re.search(
            r"\b(?:sort(?:ed)?|order(?:ed)?\s+by|ascending|descending|highest first|lowest first|ranked?\s+by)\b",
            q,
            re.I,
        ):
            matched.pop("sort", None)

        intents = list(matched.keys())
        if not intents:
            intents = ["lookup"]

        direction = rank_dir
        if direction is None:
            if re.search(r"\b(desc(?:ending)?|highest|largest|most expensive|highest first)\b", q, re.I):
                direction = "DESC"
            elif re.search(r"\b(asc(?:ending)?|lowest|smallest|cheapest|lowest first)\b", q, re.I):
                direction = "ASC"

        tie_ambiguous = bool(
            "ranking" in matched
            and re.search(r"\b(?:with ties|including ties|or tied|tie[- ]?break)\b", q, re.I)
        )

        # Conflicting ascending + descending clues
        if re.search(r"\b(asc(?:ending)?|lowest first)\b", q, re.I) and re.search(
            r"\b(desc(?:ending)?|highest first)\b", q, re.I
        ):
            conflicting_signals.append("Conflicting ascending and descending sort directions requested.")

        primary = self._primary(intents, matched)

        return {
            "primary_intent": primary,
            "intents": intents,
            "sort_direction_hint": direction,
            "limit_hint": limit_hint,
            "ranking_signals": rank_signals,
            "tie_ambiguous": tie_ambiguous,
            "conflicting_signals": conflicting_signals,
            "ambiguous_intents": bool(conflicting_signals),
            "language_hints": {
                "telugu_script": bool(re.search(r"[\u0C00-\u0C7F]", q)),
                "english_words": bool(re.search(r"[A-Za-z]", q)),
            },
            "evidence": matched,
            "confidence": "ambiguous" if conflicting_signals else "heuristic",
        }

    @staticmethod
    def _primary(intents: list[str], matched: dict[str, list[str]]) -> str:
        # Subquery comparison ("higher than the average") uses an aggregate inside subquery,
        # not outer scalar average! Prioritize subquery / ranking / having / group cleanly.
        if "subquery" in matched:
            return "subquery"
        if "ranking" in matched:
            return "ranking"
        if "having" in matched:
            return "having"
        for name in ("count", "average", "sum", "minimum", "maximum", "comparison", "group", "sort", "filter", "lookup"):
            if name in intents:
                return name
        return intents[0]
