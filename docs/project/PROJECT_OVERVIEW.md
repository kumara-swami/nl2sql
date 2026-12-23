# Project Overview

## Official Title

**Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing**

## Purpose

This B.Tech final-year research project aims to build a **dataset-independent Natural Language to SQL (NL-to-SQL) system** that lets users upload arbitrary CSV or Excel datasets and query them in natural language without writing SQL. The system automatically ingests tabular datasets into SQLite, inspects physical schemas dynamically, translates natural-language questions into read-only SQLite `SELECT` queries using a local **Qwen 2.5 (`1.5B`)** model via **Ollama**, validates and repairs generated SQL before execution, and presents structured tables, explanations, and visual summaries.

## Research Objectives

1. **Dataset-Independent Schema Understanding:** Support dynamic upload of single and multiple CSV/Excel files, preserving irregular physical identifiers (e.g., spaces, dots, trailing whitespace) and conservatively inferring candidate inter-table relationships.
2. **Reliable SQL Generation & Safety:** Combine structured query planning, clarification gating, AST-based validation (`sqlglot`), bounded LLM repair, and SQLite authorizer enforcement (`sqlite3.set_authorizer`) to prevent destructive queries and ungrounded hallucinations.
3. **Conversational Query Processing:** Support multi-turn follow-up queries (e.g., filtering or counting over previously retrieved cohorts, or replacing prior filter constraints) via context tracking and condition merging.
4. **Multilingual Query Processing (English & Telugu):** Enable users to ask analytical questions in English and Telugu (`\u0C00-\u0C7F`) against English-header relational tables.
5. **Explainability & Visualization:** Provide deterministic natural-language explanations of executed SQL queries alongside tabular results and chart-ready payloads.

## Existing Capabilities vs. Current State (Baseline)

| Capability | Current Baseline Reality |
|---|---|
| CSV / `.xlsx` upload & SQLite ingestion | Implemented and verified in isolated tests; `.xls` fails because `xlrd` is not installed. |
| Multi-table upload (`/upload-multiple`) | Implemented in backend with overlap-based relationship inference; **not wired in React frontend**. |
| Dynamic schema extraction & profiling | Implemented and verified (`SchemaExtractor`, `SchemaAnalyzer`, `SchemaManager`). |
| Query intelligence & clarification gating | Implemented (`IntentClassifier`, `QuestionAnalyzer`, `QueryPlanner`); stops before LLM on unverified joins. |
| Local Qwen 2.5 (`qwen2.5:1.5b`) via Ollama | Connected and verified live on a simple prompt; CPU-only inference (~4–13s per call). |
| SQL validation & read-only execution | AST validation + hardened `sqlite3.set_authorizer` implemented; **currently broken on single-table semantic hints** due to a qualifier bug in `SQLValidator._column_matches`. |
| Conversational follow-ups | Works for basic single-table `AND` filter refinement in `ContextResolver`; lacks persistent sessions, JOIN/OR support, and frontend chat UI. |
| English & Telugu processing | English works structurally; Telugu is **partially implemented** via ~10 regex cues and 3 hardcoded city aliases (`VISAKHAPATNAM`, `SRIKAKULAM`, `GUNTUR`). |
| SQL explanations & Answer summary | `SQLExplainer` and `AnswerGenerator` implemented (`AnswerGenerator` outputs English only and is not rendered by frontend). |
| Visualizations (Chart.js) | Single-value stat card works; **bar/pie charts are unreachable** because `VisualizationEngine` checks for `"two_column"` which `ResultProcessor` never emits. |
| Frontend UI | React 19 + Vite single-page app; imports `axios` which is missing from `frontend/package.json` and `frontend/node_modules`. |
