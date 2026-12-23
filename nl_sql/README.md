# NL-to-SQL Query Intelligence Layer — Phase 2

This package adds three pre-SQL components:

- `IntentClassifier`: rule-based cues for lookup, filter, count, aggregate, sort, grouping, distinct, comparison and JOIN requests. It recognizes a limited set of common Telugu cues and labels the result heuristic.
- `QuestionAnalyzer`: records explicit schema table/column mentions while preserving physical identifiers exactly. It does not invent a projection when no explicit column match exists.
- `QueryPlanner`: turns analysis into a structured plan and treats inferred relationships as candidates, not guaranteed foreign keys. It flags likely multi-table requests with no relationship evidence for clarification.

## Integration status

These modules are intentionally standalone. They are not wired into `main.py` yet. Existing query routes and behavior remain unchanged until integration tests cover the complete pipeline.

## Test

From this directory, with Python and pytest installed:

```bash
python -m pytest -q
```

The tests validate the rule-based components only. They do not establish end-to-end SQL correctness or runtime compatibility with the user's local environment.
