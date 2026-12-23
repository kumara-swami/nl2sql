# NL-to-SQL Phase 3 — SQL Generation, Validation Gate and Correction

This phase adds a separated SQL generation stage that consumes the Phase 2 structured plan, a validation gate that enforces syntax/schema/read-only checks, and a bounded repair component. The components are standalone and are not yet wired into `main.py`.

## Modules
- `sql/sql_generator.py`: builds a prompt from the user's question, plan and schema; asks the configured Qwen/Ollama client for one SQL candidate. Default generation budget is configurable (256 tokens, minimum 128).
- `sql/sql_validation_gate.py`: calls the existing `SQLValidator` to parse exactly one statement, enforce SELECT-only, and validate referenced tables/columns.
- `sql/sql_corrector.py`: permits at most two repair attempts (one by default), then accepts a candidate only if it passes the full gate. It preserves the original SQL and validation trace.
- `intelligence/`: Phase 1 Schema Analyzer and Phase 2 query intelligence modules are included.

## Integration status
No existing backend files, endpoints, database, or `main.py` are changed. Do not replace your backend yet. Integration must be done only after dependency installation and end-to-end tests against the actual backend environment.

## Tests
Run from this folder:

```bash
python -m pytest -q
```

The test suite uses a fake model and fake validator to test prompt construction, clarification stop, bounded repair, and validation-gate behavior. It does not prove Qwen model quality or real SQLGlot/database correctness. The runtime validation gate imports the existing backend `sql_validator.py` when no validator factory is injected; ensure `sqlglot` is installed and that the backend's module path is configured.

## Planned integration contract

The intended request flow is:

1. Build the current schema/profile.
2. `QuestionAnalyzer(schema).analyze(question)`.
3. `QueryPlanner(schema).build_plan(analysis)`.
4. If the plan requires clarification, return a clarification response without calling Qwen.
5. `SQLGenerator(qwen_client).generate(question, plan, schema)`.
6. `SQLCorrector(qwen_client, validator_factory=...).correct(question, plan, schema, candidate)`.
7. Execute only the returned SQL when `valid` is `True`, using a separately hardened read-only executor.

The existing `/query` route has not been modified because its full response contract and current local dependency/runtime behavior must be preserved during integration. The gate checks parse, schema references and read-only statement type; it does not prove that a query expresses the user's intended meaning. A result verifier and golden end-to-end tests remain required before production use.
