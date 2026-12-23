# NL-to-SQL Phase 4 — Execution and Result Verification

This package contains Phase 1–3 modules plus Phase 4 execution and verification modules.
It is an isolated development bundle; it has **not** been wired into the existing FastAPI
`main.py` yet.

## New Phase 4 modules

- `execution/query_executor.py`: SQLite-only execution, one statement, SQLite authorizer
  denies writes/schema changes/ATTACH/DETACH/PRAGMA, bounded fetch (`max_rows`).
- `verification/result_verifier.py`: checks result structure, optional requested projection,
  and exact golden expectations. Without an independent expected result, it explicitly
  reports that semantic correctness is unproven.
- `verification/answer_generator.py`: deterministic natural-language result summary; it
  refuses to present a result as confirmed if verification failed.
- `tests/test_phase4_golden.py`: real SQLite golden tests based on the hospital datasets.

## Run tests

From this directory:

```bash
python -m pytest -q
```

Dependencies for the copied Phase 1–3 modules may include SQLAlchemy and SQLGlot; the
Phase 4 executor and golden tests use Python's standard-library SQLite driver.

## Integration status

Not integrated into `main.py`. Existing endpoint contracts and the current production
pipeline remain untouched. Next step is integration after reviewing the actual Phase 1–3
interfaces against the latest backend source and running end-to-end tests.
