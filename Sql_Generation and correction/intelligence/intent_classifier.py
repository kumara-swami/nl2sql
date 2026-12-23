from __future__ import annotations

import re
from typing import Any


class IntentClassifier:
    """Rule-based, explainable first-pass classifier for NL-to-SQL requests.

    It does not generate SQL. Its output is evidence for the planner and LLM.
    English and a small set of common Telugu query cues are recognized; unknown
    language is retained rather than guessed.
    """

    PATTERNS = {
        "count": [r"\bhow many\b", r"\bcount\b", r"\bnumber of\b", r"ఎంత మంది", r"ఎన్ని"],
        "average": [r"\baverage\b", r"\bavg\b", r"సగటు"],
        "sum": [r"\btotal\b", r"\bsum\b", r"\bcombined\b", r"మొత్తం"],
        "minimum": [r"\bminimum\b", r"\bsmallest\b", r"\blowest\b", r"\bminimum value\b"],
        "maximum": [r"\bmaximum\b", r"\blargest\b", r"\bhighest\b", r"\btop\b"],
        "group": [r"\bgroup(?:ed)? by\b", r"\bfor each\b", r"\bper\b", r"ప్రతి"],
        "sort": [r"\bsort\b", r"\border\b", r"\barrange\b", r"ascending\b", r"descending\b", r"క్రమంలో"],
        "filter": [r"\bwhere\b", r"\bwhose\b", r"\bwith\b", r"\bolder than\b", r"\byounger than\b", r"\bgreater than\b", r"\bless than\b", r"\babove\b", r"\bbelow\b", r"కంటే ఎక్కువ", r"కంటే తక్కువ", r"నుండి"],
        "join": [r"\bjoin\b", r"\bacross\b", r"\balong with\b", r"\bfrom both\b", r"\brelated tables\b", r"తో పాటు"],
        "distinct": [r"\bdistinct\b", r"\bunique\b", r"\bdifferent\b", r"ప్రత్యేకమైన"],
        "comparison": [r"\bcompare\b", r"\bcomparison\b", r"\bversus\b", r"\bvs\.?\b"],
    }

    def classify(self, question: str) -> dict[str, Any]:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("Question cannot be empty.")
        q = re.sub(r"\s+", " ", question).strip()
        intents = [name for name, patterns in self.PATTERNS.items()
                   if any(re.search(p, q, re.IGNORECASE) for p in patterns)]
        if not intents:
            intents = ["lookup"]
        direction = "DESC" if re.search(r"\b(desc(?:ending)?|highest|largest|top)\b", q, re.I) else (
            "ASC" if re.search(r"\b(asc(?:ending)?|lowest|smallest)\b", q, re.I) else None)
        return {
            "primary_intent": self._primary(intents),
            "intents": intents,
            "sort_direction_hint": direction,
            "language_hints": {"telugu_script": bool(re.search(r"[\u0C00-\u0C7F]", q)), "english_words": bool(re.search(r"[A-Za-z]", q))},
            "evidence": {name: [p for p in patterns if re.search(p, q, re.I)]
                         for name, patterns in self.PATTERNS.items()
                         if name in intents},
            "confidence": "heuristic",
        }

    @staticmethod
    def _primary(intents: list[str]) -> str:
        for name in ("count", "average", "sum", "minimum", "maximum", "comparison", "lookup"):
            if name in intents:
                return name
        return intents[0]
