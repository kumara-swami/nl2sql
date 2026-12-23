# Phase 10 — Experiment Design (Baselines, Ablations & Reproducibility)

**Implementation:** `research/phase10/experiment_runner.py`  
**Status:** Harness built & unit-tested (`7/7` synthetic harness tests pass); **live experiments `[Pending live evaluation]`** (awaiting Ollama + `qwen2.5:1.5b` and human dataset validation).

---

## 1. Fair Baseline vs Proposed System Comparison

| Aspect | Baseline A (`prompt_only_baseline`) | Proposed System (`full`) |
|---|---|---|
| Model & tag | `qwen2.5:1.5b` | `qwen2.5:1.5b` (identical digest) |
| Decoding config | `temperature=0.0`, `num_ctx=4096`, `seed=42` | `temperature=0.0`, `num_ctx=4096`, `seed=42` |
| Input | Question + raw schema DDL | Question + full pipeline |
| Multilingual normalization | OFF | ON |
| Schema linking & relationship graph | OFF | ON |
| QueryIR & structured query planning | OFF | ON |
| Conversation IR updates | OFF (stateless) | ON (persistent state) |
| **SQL validation & read-only execution** | **ON (IDENTICAL Phase 5 gate!)** | **ON (IDENTICAL Phase 5 gate!)** |
| Database state & question order | Identical snapshot & order | Identical snapshot & order |

*Hard guard in `experiment_runner.py`:* `allow_sql_validation_bypass=True` raises `ValueError` unconditionally across **every** experiment and ablation mode.

---

## 2. Planned Ablation Matrix (`VALID_ABLATION_MODES`)

| Mode ID | Components Removed | Primary Question Answered | Expected Status |
|---|---|---|---|
| `full` | None (complete accepted pipeline) | Reference proposed system | `[Pending live evaluation]` |
| `no_multilingual_norm` | Language detection/normalization | Quantifies RQ2/H2 contribution on `te`, `mixed`, `transliterated_te` | `[Pending live evaluation]` |
| `no_schema_linking` | Schema linking enhancements | Quantifies table/column P/R/F1 and column-error impact | `[Pending live evaluation]` |
| `no_relationship_intel` | Relationship discovery & confirmed graph | Quantifies multi-table `JOIN` accuracy & clarification rate | `[Pending live evaluation]` |
| `no_query_ir` | Structured QueryIR & plan guidance | Quantifies `HAVING`/`WHERE`, aggregation & complex query impact | `[Pending live evaluation]` |
| `no_conversation_updates` | Persistent `ConversationalIRUpdater` | Quantifies RQ3/H4 multi-turn follow-up preservation | `[Pending live evaluation]` |
| `prompt_only_baseline` | All pipeline modules above (except SQL gate!) | End-to-end gain over raw `qwen2.5:1.5b` | `[Pending live evaluation]` |

*Note:* Ablations run inside the isolated `research/phase10/` harness — **zero** production code paths are destabilized.

---

## 3. Reproducibility Manifest Schema (`manifest.json`)

Every run exported by `export_experiment_outputs()` writes 4 separate artifacts under `<output_dir>/<experiment_id>/`:
1. `manifest.json` — `experiment_id`, `ablation_mode`, `timestamp_utc`, `git_commit`, `git_branch`, `dataset_path`, `dataset_sha256`, `split_hash`, `model_tag`, `model_digest`, `generation_settings` (`temperature`, `num_ctx`, `seed`, `prompt_version`), `database_version`, `schema_version`, `evaluation_script_version`, `python_version`, `platform`, `processor`, `sql_security_validation_enabled: true`, `ollama_status`.
2. `raw_records.jsonl` — immutable per-record generations, timings, validation/execution outcomes, actual/expected rows.
3. `derived_metrics.json` — recomputable output of `compute_metrics()`.
4. `failure_distribution.json` — output of `failure_distribution()`.

## 4. Planned Execution Command (Once Ollama + Human Review Ready)

```text
# 1. Verify Ollama & exact model digest
ollama --version
ollama list
# 2. Verify dataset human-validation gate and execute smoke test -> held-out test_30 -> ablations
.\backend\venv\Scripts\python.exe -B -m research.phase10.dataset_audit
```
*(No live runner executes when Ollama is unavailable: `require_live_ollama_or_raise()` blocks FakeLLM substitution.)*
