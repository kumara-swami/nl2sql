from __future__ import annotations

from typing import Any


SUPPORTED_LANGUAGES = frozenset({"en", "te", "mixed", "transliterated_te"})


def resolve_response_language(
    preferred_language: str | None = None,
    detected_language: str | None = None,
) -> str:
    """Resolve user-facing response language: explicit preference -> detected -> en."""
    pref = str(preferred_language or "").strip().casefold()
    if pref in {"en", "te", "mixed"}:
        return pref
    det = str(detected_language or "en").strip().casefold()
    if det == "transliterated_te":
        return "te"
    if det in {"en", "te", "mixed"}:
        return det
    return "en"


def localize_clarification(
    clarification_type: str,
    english_message: str,
    language: str = "en",
    details: dict[str, Any] | None = None,
) -> str:
    """
    Produce localized clarification prompt for ``en``, ``te``, or ``mixed``
    without altering internal clarification types or SQL identifiers.
    """
    lang = resolve_response_language(language)
    if lang == "en":
        return english_message

    d = details or {}
    cands = d.get("candidates") or []
    cand_txt = ", ".join(str(c) for c in cands[:6])

    if clarification_type == "relationship_confirmation":
        lt = d.get("left_table", "table1")
        lc = d.get("left_column", "col1")
        rt = d.get("right_table", "table2")
        rc = d.get("right_column", "col2")
        if lang == "te":
            return (
                f"{lt}.{lc} మరియు {rt}.{rc} ఒకే అంశాన్ని (entity/key) సూచిస్తున్నాయా? "
                f"JOIN కోసం {lc} = {rc} సంబంధాన్ని నిర్ధారించండి (Confirm)."
            )
        return (
            f"{lt}.{lc} మరియు {rt}.{rc} ఒకే entity/key నా? "
            f"JOIN చేయడానికి ఈ relationship ను confirm చేయండి."
        )

    if clarification_type in {"ambiguous_column", "column_disambiguation", "ambiguous_aggregation"}:
        if lang == "te":
            return (
                f"మీరు ఏ కాలమ్‌ను సూచిస్తున్నారు: {cand_txt}?"
                if cand_txt
                else "దయచేసి ఏ కాలమ్‌ను ఉపయోగించాలో స్పష్టం చేయండి."
            )
        return (
            f"మీరు ఏ column ను ఉద్దేశించారు: {cand_txt}?"
            if cand_txt
            else "దయచేసి ఏ column కావాలో clarify చేయండి."
        )

    if clarification_type == "ambiguous_value":
        if lang == "te":
            return (
                f"మీరు ఏ విలువను ఉద్దేశించారు: {cand_txt}?"
                if cand_txt
                else "సరిపోయే విలువను స్పష్టం చేయండి."
            )
        return (
            f"మీరు ఏ filter value ను ఉద్దేశించారు: {cand_txt}?"
            if cand_txt
            else "దయచేసి filter value ను clarify చేయండి."
        )

    if clarification_type in {"stale_context", "expired_clarification"}:
        if lang == "te":
            return (
                "డేటాసెట్ లేదా స్కీమా మారినందున మునుపటి సంభాషణ సందర్భం చెల్లదు. "
                "దయచేసి కొత్త ప్రశ్నతో ప్రారంభించండి లేదా query context ను reset చేయండి."
            )
        return (
            "Schema మారడం వల్ల previous conversation context invalidate అయింది. "
            "దయచేసి reset చేసి మళ్లీ అడగండి."
        )

    if clarification_type in {"ambiguous_date_column", "ambiguous_relative_date", "invalid_date"}:
        if lang == "te":
            return "తేదీ కాలమ్ లేదా తేదీ పరిధిని స్పష్టంగా పేర్కొనండి (ఉదా: YYYY-MM-DD)."
        return "దయచేసి date column లేదా స్పష్టమైన date format (YYYY-MM-DD) ఇవ్వండి."

    if clarification_type == "disconnected_tables":
        if lang == "te":
            return "ఎంచుకున్న టేబుళ్లను కలుపుటకు ఆమోదించిన సంబంధం (relationship) కనుగొనబడలేదు."
        return "ఎంచుకున్న tables మధ్య approved relationship లేదు."

    # Preserve English detail cleanly alongside Telugu prefix if specific fallback
    if lang == "te":
        return f"స్పష్టత అవసరం: {english_message}"
    return f"Clarification అవసరం: {english_message}"


def localize_error(
    error_type: str,
    english_message: str,
    language: str = "en",
) -> str:
    """
    Localize user-facing error descriptions cleanly while keeping internal
    ``error_type`` codes and HTTP status codes completely invariant.
    """
    lang = resolve_response_language(language)
    if lang == "en":
        return english_message

    templates_te = {
        "execution_timeout": "క్వెరీ అమలు సమయం ముగిసింది (execution timeout). దయచేసి మీ ప్రశ్నను మరింత నిర్దిష్టంగా అడగండి.",
        "model_timeout": "భాషా నమూనా (Qwen) నుండి స్పందనకు ఎక్కువ సమయం పట్టింది. దయచేసి మళ్లీ ప్రయత్నించండి.",
        "model_unavailable": "ప్రస్తుతం Qwen భాషా నమూనా అందుబాటులో లేదు.",
        "sql_validation_failure": "రూపొందించిన SQL భద్రతా మరియు స్కీమా తనిఖీలను ఉత్తీర్ణత కాలేదు; క్వెరీ అమలు చేయబడలేదు.",
        "read_only_violation": "భద్రతా కారణాల వల్ల కేవలం read-only SELECT క్వెరీలు మాత్రమే అనుమతించబడతాయి.",
        "unauthorized_table": "ప్రస్తుత వర్క్‌స్పేస్‌లో అనుమతించని టేబుల్‌ను యాక్సెస్ చేయడానికి ప్రయత్నించబడింది.",
        "resource_limit_exceeded": "క్వెరీ పరిమాణం లేదా ఫలిత పరిమితి దాటింది.",
        "missing_table": "ప్రస్తుత వర్క్‌స్పేస్‌లో సంబంధిత డేటాసెట్ టేబుల్ కనుగొనబడలేదు.",
        "unknown_language": "ప్రశ్న యొక్క భాషను గుర్తించలేకపోయాము. దయచేసి English లేదా తెలుగులో అడగండి.",
    }
    templates_mixed = {
        "execution_timeout": "Query execution timeout అయింది. దయచేసి query ను narrow చేయండి.",
        "model_timeout": "Qwen model response timeout అయింది. దయచేసి మళ్లీ try చేయండి.",
        "sql_validation_failure": "Generated SQL validation pass కాలేదు; query execute చేయబడలేదు.",
        "read_only_violation": "Security వల్ల కేవలం read-only SELECT queries మాత్రమే allowed.",
        "missing_table": "Active workspace లో సంబంధిత table కనుగొనబడలేదు.",
    }
    if lang == "te" and error_type in templates_te:
        return templates_te[error_type]
    if lang == "mixed" and error_type in templates_mixed:
        return templates_mixed[error_type]
    return english_message
