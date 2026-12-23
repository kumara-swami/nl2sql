# Development Workflow & Engineering Standards

These rules govern all implementation phases following Phase 0.

## 1. Coding Standards

1. **Preserve Working Implementations:** Do not rebuild or rewrite functioning subsystems when targeted fixes suffice.
2. **Separation of Concerns:** Keep HTTP routing/serialization in FastAPI route handlers and extract business logic, SQL AST manipulation, and state management into cohesive modules.
3. **Single-Responsibility & Shallow Nesting:** Keep functions small, focused, and easy to unit-test.
4. **Input Validation & Explicit Exceptions:** Validate uploaded files (extensions, emptiness, size, encoding), request payloads, and configuration parameters explicitly. Never swallow errors silently.
5. **No Hardcoded Environment Settings:** Avoid machine-specific paths, credentials, or hardcoded URLs where configurable defaults/environment variables should be used.
6. **Dataset Independence:** Never hardcode table names (e.g., `dataset`), column names (e.g., `NAME `), or domain entity words (e.g., `same patient`) in core logic.
7. **Dataset-Independent Multilingual Logic:** Keep English/Telugu (and future language) processing generalizable rather than relying on dataset-specific lookup tables.
8. **AST Over Fragile Regex:** Use `sqlglot` AST parsing and transformations rather than regex string splitting when inspecting or rewriting SQL.
9. **Resource Hygiene:** Always dispose SQLAlchemy `Engine` instances and close SQLite connections in `finally` blocks or context managers.

## 2. Testing Standards

Every implementation phase MUST include and report:
- **Unit Tests:** Isolated checks for new/modified functions and classes.
- **Integration Tests:** End-to-end API route tests using isolated temporary databases (`tempfile.TemporaryDirectory()`).
- **Regression Tests:** Explicit tests covering previously fixed bugs (e.g., `_column_matches`, engine disposal, visualization payloads).
- **Negative & Edge-Case Tests:** Invalid SQL, destructive SQL attempts, missing columns, ambiguous joins, empty datasets, malformed uploads.
- **Live-Model vs. Mocked Separation:** Explicitly distinguish `FakeLLM` deterministic pipeline tests from live `qwen2.5:1.5b` / Ollama evaluation runs. Never present mocked LLM passes as proof of model accuracy.

## 3. Phase Execution Workflow

Before starting or finishing any future phase:

1. Inspect all relevant existing files before editing.
2. Identify upstream/downstream callers and contract dependencies.
3. Make targeted, minimal edits preserving existing working behavior.
4. Run unit, integration, and lint/build checks relevant to the phase.
5. Inspect the final diff to verify no unintended changes or leaked artifacts.
6. Document every created/modified file and test result accurately.
7. Report any incomplete or blocked items honestly — never advance phases merely because code was generated; all phase acceptance criteria must pass.
