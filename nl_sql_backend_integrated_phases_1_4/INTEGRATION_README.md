# NL-to-SQL Backend — Integrated Phases 1–4

This folder contains a separate integrated copy of the existing FastAPI backend. The original `backend.zip` was not modified.

## What was integrated

- **Phase 1 — Schema Analyzer:** Builds a dynamic database profile after single-file and multi-file uploads. The existing public schema structure is preserved.
- **Phase 2 — Query Intelligence:** Analyzes the language-normalized, conversation-resolved question and builds a structured query plan. The plan and schema profile are added to the existing prompt as advisory context.
- **Phase 3 — SQL Generation and Correction:** The existing contextual PromptBuilder remains in place. `SQLGenerator` now sends its prompt to Qwen with the Phase 3 token budget. The bounded `SQLCorrector` is used as an additional repair path, and `SQLValidationGate` provides an independent final validation check.
- **Phase 4 — Execution and Verification:** SQL is executed through the SQLite read-only authorizer with a bounded result size. Result integrity is checked and a deterministic result summary is added to the API response.

## Preserved backend routes

- `GET /`
- `POST /upload`
- `POST /upload-multiple`
- `GET /schema`
- `POST /query`

The existing upload, conversation, language-processing, SQL normalization, result processing, explanation, and visualization pipeline remains in place.

## Dependencies

Install from the backend directory:

```bash
python -m pip install -r requirements.txt
```

Run the backend from the `backend` directory:

```bash
uvicorn main:app --reload
```

The SQL model requires Ollama and the configured `qwen2.5:1.5b` model to be available locally.

## Tests completed in this integration pass

- 19 isolated module tests passed.
- FastAPI application import and route registration passed.
- Integrated `/query` route smoke test passed with a stubbed Qwen response on the 395-row student dataset.
- Integrated `/query` route smoke test passed with a stubbed Qwen response on the two-table hospital dataset, returning seven joined rows.
- Schema profiling, query planning, SQL validation, read-only execution, and result verification were exercised against both datasets.

## Still required before production use

- Run the application with the real local Ollama/Qwen model and verify live generation.
- Test English and Telugu queries, follow-up questions, upload endpoints, and visualizations through the actual frontend.
- Evaluate ambiguous JOINs and semantic correctness on additional user datasets.

The smoke tests used a stubbed model response; they do not establish real-model accuracy or complete frontend end-to-end correctness. The Phase 4 verifier checks result integrity, but without an independent expected answer it does not prove semantic correctness.
