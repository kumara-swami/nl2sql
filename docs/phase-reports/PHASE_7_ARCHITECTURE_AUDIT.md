# Phase 7 Architecture Audit – Multilingual Query Processing

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Phase:** Phase 7 – Multilingual Query Processing  
**Date:** 2026-12-22  
**Baseline Verified Prior to Code Changes:**
- Pre-change backup created & verified: `backups/source_phase7_prechange_20261222.zip` (`605,525` bytes, `211` files, `testzip() = None`); all `14` prior archives verified (`testzip() = None`) and `data_phase2_prechange_nl_to_sql_20261217.sqlite` `PRAGMA integrity_check = ok`
- Production DB (`backend/databases/nl_to_sql.db`): `49,152` bytes, SHA-256 `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`, tables `hospital` (`7`), `hospital_data_1` (`7`)
- Production `registry.db` exists: `False`
- `backend/uploaded_datasets/`: `40` files, `380,629` bytes, manifest SHA-256 `6d2b847aec85221621a8e0bbdbe5a9df48e9168be502d0ad9bcd8aa5576a7c9d`

---

## 1. Existing Language & Query Processing Audit

Following imports and execution paths across `backend/language/`, `backend/intelligence/`, `backend/conversation/`, `backend/llm/`, `backend/verification/`, `backend/result/`, `backend/explanation/`, `backend/main.py`, and `frontend/src/`:

1. **No Dedicated Language Detection (`backend/language/`):**
   - Only `QueryProcessor` exists in `backend/language/query_processor.py`.
   - `main.py` line 4096 infers `language = "te"` solely from `question_analysis.get("intent", {}).get("language_hints", {}).get("telugu_script")`, missing `"mixed"`, `"transliterated_te"`, `"unknown"`, script proportions, or contextual resolution of short follow-ups (`"Yes"`, `"అవును"`, `"వాటిని"`, `"Those"`).
2. **Partial / Fragmented Telugu Unicode Handling:**
   - `QueryProcessor` handles basic Telugu comparison cues (`కంటే ఎక్కువ`, `కంటే తక్కువ`, `కనీసం`, `గరిష్టంగా`, `సమానం`) and a hardcoded 3-city dictionary (`VISAKHAPATNAM`, `SRIKAKULAM`, `GUNTUR`).
   - `IntentClassifier` includes only 7 Telugu regex fragments (`ఎంత మంది`, `ఎన్ని`, `సగటు`, `మొత్తం`, `ప్రతి`, `క్రమంలో`, `కంటే ఎక్కువ`, `కంటే తక్కువ`, `నుండి`, `తో పాటు`, `ప్రత్యేకమైన`) and fails on Telugu Top-N/ranking (`మొదటి ఐదు`, `టాప్ 3`, `అత్యధికం`, `అత్యల్పం`), Telugu range/logical keywords (`మధ్య`, `మరియు`, `లేదా`, `కాదు`, `మాత్రమే`), Telugu aggregation equivalents (`గరిష్టం`, `కనిష్టం`, `సంఖ్య`), Telugu grouping (`వారీగా`, `ప్రకారం`, `ఒక్కో`), Telugu SOV postpositions (`లో`, `నుండి`, `నుంచి`, `కి`, `కు`, `తో`), and Telugu number words (`ఒకటి`..`వంద`).
3. **No Transliterated Telugu Detection or Normalization:**
   - Latin-script Telugu such as `"Vizag lo unna customers chupinchu."` or `"Prathi region ki total sales chupinchu."` is treated identically to plain English and fails intent/filter/grouping extraction without transliteration recognition.
4. **English-Only Column & Schema Linking (`semantic_linker.py`, `question_analyzer.py`):**
   - `QuestionAnalyzer` and `SemanticColumnLinker` tokenize only `[a-z0-9]+` ASCII identifiers and maintain English `TERM_SYNONYM_GROUPS` (`name`, `age`, `salary`, `city`, etc.). Pure Telugu column phrases (`పేరు`, `వయస్సు`, `జీతం`, `నగరం`, `విభాగం`, `అమ్మకాలు`, `మార్కులు`, `విద్యార్థులు`) yield zero column links.
   - Because `QueryUnderstandingEngine` relies on `SemanticColumnLinker` and English keyword patterns, equivalent Telugu and English questions currently diverge into incomplete or empty `QueryIR` structures.
5. **Code-Switched Questions & Literal Filter Value Preservation:**
   - Mixed queries like `"CSE department లో 80 కంటే ఎక్కువ marks వచ్చిన students చూపించు"` partially extract `marks > 80` via Pattern 2b in `QueryProcessor`, but fail `"CSE department లో"` equality extraction, OR-groups (`"CSE లేదా ECE"`), and `QueryUnderstandingEngine` clause boundaries (`కి`, `లో`, `నుండి` are not masked/normalized cleanly).
   - Literal values in mixed/Telugu text (such as `"విశాఖపట్నం"` vs schema candidate `"Vizag"` / `"Visakhapatnam"` / `"Visakhapatnam Rural"`) need bounded schema-candidate lookup rather than blind 3-city replacement.
6. **Qwen Prompt Construction (`backend/llm/prompt_builder.py`):**
   - Preserves original text cleanly inside `QUESTION`, but does not surface `detected_language`, `normalized_question`, bilingual schema aliases, or explicit cross-lingual grounding rules instructing Qwen never to translate SQL identifiers while relying on the language-neutral `QueryIR` plan.
7. **English-Only Explanations, Answers & Clarifications (`AnswerGenerator`, `ResultProcessor`, `SQLExplainer`, `main.py`):**
   - `AnswerGenerator.generate()` accepts `language: str = "en"` yet ignores it completely, always returning English strings (`"Found 2 result row(s)..."`, `"No matching records were found."`).
   - `SQLExplainer`, `ResultProcessor` messages, relationship confirmations, error messages, validation errors, and timeouts are exclusively English.
   - No localized clarification templates or conversational language-preference tracking exist.
8. **Conversational Language Continuity & Persistence (`registry.py`, `dialogue_state.py`, `ir_updater.py`, `main.py`):**
   - `conversation_messages` and `conversation_states` do not currently persist message-level `source_language` / `preferred_response_language` metadata, and `FollowUpClassifier` / `ConversationalIRUpdater` only recognize English delta phrases (`only those`, `instead`, `remove ... filter`, `sort by`, `top N`, `average`) rather than Telugu/transliterated equivalents (`వీరిలో`, `వాటిలో`, `బదులుగా`, `తీసివేయి`, `క్రమంలో`, `మొదటి N`).
9. **Frontend UI (`App.jsx`, `api.js`):**
   - Passes strings verbatim to FastAPI JSON (UTF-8), but has no conversation/response language selector (`auto` / `en` / `te` / `mixed`), no Telugu/localized explanation or clarification badge display, and no display of `answer.answer` vs `explanation` in conversational bubbles.

---

## 2. Proposed Multilingual Architecture

```text
Original User Question (en | te | mixed | transliterated_te)
  ▼
LanguageDetector (backend/language/language_detector.py)
  ├─ Unicode Telugu script ratio + Latin token analysis + Telugu/translit lexicons
  ├─ Prior conversation language context (for short follow-ups like "Yes" / "అవును" / "వాటిని")
  └─ Structured metadata: language, script, confidence (heuristic, uncalibrated), proportions, evidence
  ▼
MultilingualNormalizer (backend/language/multilingual_normalizer.py)
  ├─ NFC Unicode normalization, whitespace, Telugu punctuation, Telugu number words
  ├─ Safe grammatical cue & SOV postposition normalization (లో/నుండి/కి/తో/కంటే/మధ్య/మరియు/లేదా/వారీగా/క్రమంలో)
  ├─ Scoped deterministic transliteration lexicon (lo, nundi, kanna ekkuva/takkuva, chupinchu, prathi, ...)
  ├─ Bilingual schema alias & entity linking hints (preserving literal values separately from schema labels)
  └─ Produces structured NormalizedMultilingualQuery (retaining original_question verbatim)
  ▼
Bilingual Schema & Value Grounding (semantic_linker.py, question_analyzer.py, query_understanding.py)
  ├─ Maps Telugu/translit schema terms -> physical English table/column names (never translating SQL identifiers)
  ├─ Preserves literal filter values & inspects bounded schema candidates (exact vs alias vs ambiguous)
  └─ Converges ALL 4 language forms into the IDENTICAL QueryIR schema (query_ir.py)
  ▼
Existing Shared Pipeline (QueryPlanner -> PromptBuilder(4096) -> Qwen 2.5 1.5B -> SQLValidationGate -> QueryExecutor)
  ▼
Language-Aware Response Layer (AnswerGenerator, localized errors/clarifications, DialogueState persistence)
```

---

## 3. Module Responsibilities & Plan

| Module | Change | Key Responsibilities |
|---|---|---|
| `backend/language/language_detector.py` | Create | Classify `en`, `te`, `mixed`, `transliterated_te`, `unknown`; track token proportions, script, heuristic confidence, contextual short-reply fallback |
| `backend/language/multilingual_normalizer.py` | Create | NFC Unicode cleanup, Telugu numerals/number words, postposition & SOV grammatical cue normalization, scoped transliteration normalization, literal value preservation, LRU caching of stateless text normalization |
| `backend/language/localization.py` | Create | Language-aware templates (`en`, `te`, `mixed`) for clarifications (missing table, ambiguous column/value, relationship confirmation, unsupported query, invalid date) & error categories while keeping `error_type` / HTTP status unchanged |
| `backend/language/query_processor.py` | Modify | Integrate `LanguageDetector` + `MultilingualNormalizer` + bounded schema candidate filter-value resolution alongside backward-compatible semantic hints |
| `backend/intelligence/semantic_linker.py` | Modify | Add bilingual Telugu & transliterated column alias map + configurable dataset/workspace aliases while keeping ambiguity checks strict |
| `backend/intelligence/intent_classifier.py` & `query_understanding.py` | Modify | Accept normalized English/neutral query alongside original question so retrieval, filters, AND/OR, BETWEEN, IN, NULL, aggregates, GROUP BY, HAVING, Top-N, sorting, JOINs converge to equivalent `QueryIR` |
| `backend/conversation/*` & `storage/registry.py` | Modify | Detect Telugu/mixed/translit follow-ups (`వీరిలో`, `బదులుగా`, `తీసివేయి`), persist `source_language` + conversation `preferred_language` additively |
| `backend/llm/prompt_builder.py` | Modify | Include compact `LANGUAGE` + `NORMALIZED_QUERY` lines + explicit identifier/literal rules within strict 4096-token budget |
| `backend/verification/answer_generator.py` & `main.py` | Modify | Generate localized `en`/`te`/`mixed` result answers, preserve unknown labels safely, wire multilingual metadata & localized clarifications/errors |
| `backend/evaluation/datasets/english_telugu_nl2sql.jsonl` & `evaluator.py` | Create/Modify | 100+ semantic intents x 4 language forms (`>=300` variants), reproducible dev/test split, language-separated metrics + cross-language IR consistency check |
| `frontend/src/App.jsx`, `api.js` | Modify | Response language selector (`auto`/`en`/`te`/`mixed`), Unicode-safe display of explanations & localized clarifications |
| `backend/tests/test_phase7_multilingual.py` | Create | Comprehensive deterministic tests covering all 82 Phase 7 checklist items + live `qwen2.5:1.5b` evaluation script |
