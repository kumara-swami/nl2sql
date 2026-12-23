from __future__ import annotations

from typing import Any

try:
    from ..language.localization import resolve_response_language
except ImportError:  # pragma: no cover - top-level backend sys.path import
    from language.localization import resolve_response_language


class AnswerGenerator:
    """Produce a deterministic natural-language summary from verified results."""

    def generate(
        self,
        question: str,
        execution_result: dict[str, Any],
        verification: dict[str, Any] | None = None,
        language: str = "en",
    ) -> dict[str, Any]:
        verification = verification or {}
        lang = resolve_response_language(language)

        if not execution_result or not execution_result.get("success"):
            if lang == "te":
                message = "క్వెరీని సురక్షితంగా అమలు చేయడం సాధ్యం కాలేదు."
            elif lang == "mixed":
                message = "Query ని safely execute చేయడం సాధ్యం కాలేదు."
            else:
                message = "The query could not be executed safely."
            return {"success": False, "answer": message, "language": lang}

        if verification.get("verified") is False:
            if lang == "te":
                message = (
                    "క్వెరీ అమలైంది, కానీ ఫలితం ధృవీకరణ (verification)లో ఉత్తీర్ణత పొందలేదు. "
                    "అందువల్ల ఈ ఫలితాన్ని నిర్ధారించిన సమాధానంగా చూపించడం లేదు."
                )
            elif lang == "mixed":
                message = (
                    "Query run అయింది, కానీ result verification pass కాలేదు. "
                    "ఇది confirmed answer గా చూపబడదు."
                )
            else:
                message = (
                    "The query ran, but its result did not pass verification. "
                    "The result is not presented as a confirmed answer."
                )
            return {
                "success": False,
                "answer": message,
                "language": lang,
                "verification_status": verification.get("status"),
            }

        rows = execution_result.get("rows", [])
        columns = execution_result.get("columns", [])
        count = execution_result.get("row_count", len(rows))

        if not rows:
            if lang == "te":
                answer = "సరిపోయే రికార్డులు ఏవీ కనుగొనబడలేదు."
            elif lang == "mixed":
                answer = "Matching records ఏవీ కనుగొనబడలేదు."
            else:
                answer = "No matching records were found."
        elif len(columns) == 1 and len(rows) == 1:
            value = rows[0].get(columns[0])
            if lang == "te":
                answer = f"ఫలితం ({columns[0]}): {value}."
            elif lang == "mixed":
                answer = f"{columns[0]}: {value}."
            else:
                answer = f"{columns[0]}: {value}."
        else:
            if lang == "te":
                answer = f"{len(columns)} కాలమ్‌లతో {count} ఫలిత పంక్తులు (rows) కనుగొనబడ్డాయి."
            elif lang == "mixed":
                answer = f"{len(columns)} columns తో {count} result row(s) కనుగొనబడ్డాయి."
            else:
                answer = f"Found {count} result row(s) with {len(columns)} column(s)."

        if execution_result.get("truncated"):
            limit = execution_result.get("row_limit")
            if lang == "te":
                answer += f" ఫలితాలు మొదటి {limit} పంక్తులకు పరిమితం చేయబడ్డాయి."
            elif lang == "mixed":
                answer += f" Results మొదటి {limit} rows కు మాత్రమే limit చేయబడ్డాయి."
            else:
                answer += f" Results are limited to the first {limit} rows."

        if verification.get("status") == "integrity_checked_semantics_unproven":
            if lang == "te":
                answer += " ఫలిత సమగ్రత (integrity) తనిఖీ చేయబడింది."
            elif lang == "mixed":
                answer += " Result integrity check చేయబడింది."
            else:
                answer += " Result integrity was checked; semantic correctness has not been independently proven."

        return {
            "success": True,
            "answer": answer,
            "language": lang,
            "columns": columns,
            "rows": rows,
            "row_count": count,
            "verification_status": verification.get("status", "not_checked"),
        }
