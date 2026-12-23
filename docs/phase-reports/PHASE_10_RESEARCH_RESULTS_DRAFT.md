# Phase 10 — Research Results Draft (Evidence-Backed)

**Title:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Draft Date:** 2026-12-23  
**Important Notice:** **No Phase 10 live-model experiments have been executed yet.** Cells marked `[Pending live evaluation]` must only be populated from verified live `qwen2.5:1.5b` outputs after human dataset validation. Prior preliminary Phase 7.1 engineering measurements are reported strictly separately.

---

## 1. Research Objective
Design, harden, and rigorously evaluate a resource-conscious, read-only, multilingual (English–Telugu) and conversational NL-to-SQL system running a small CPU-friendly local model (`qwen2.5:1.5b`).

## 2. Research Questions
See [PHASE_10_RESEARCH_METHODOLOGY.md](./PHASE_10_RESEARCH_METHODOLOGY.md): **RQ1** (Text-to-SQL correctness), **RQ2** (multilingual consistency), **RQ3** (conversational context preservation), **RQ4** (component ablations), **RQ5** (CPU efficiency/reliability), **RQ6** (safe execution).

## 3. Experimental Methodology
Zero-shot/prompted `qwen2.5:1.5b` (no fine-tuning) via Ollama (`temperature=0.0`, `num_ctx=4096`, `seed=42`). Strict dev/test separation by canonical `intent_id` (`70`/`30` derived split, `seed=42`, `split_hash=9e96ad7fd8ca517d1795053b888a4d91f288f37d47663c542302975d7ef5243a`). Identical Phase 5 read-only SQL validation/execution controls applied to both baseline and proposed systems.

## 4. Dataset Descriptions
- **Custom English–Telugu Corpus (`english_telugu_nl2sql.jsonl`, SHA-256 `9f643164...`):** `400` records (`100` intents × `4` languages: `en`, `te`, `mixed`, `transliterated_te`). Quality audit flagged `36` issues (`12` unparseable follow-up clause fragments, `8` `previous_scope` pseudo-table references, `1` `mixed` tag lacking Latin script, `12` exact duplicate question groups across `intent_030..044`, and dataset-wide missing `expected_rows`/`ambiguity`/`conversation_id`). Currently **`400/400 unvalidated`**.

## 5. Human Annotation Methodology
Editable workbook created at `research/phase10/annotations/english_telugu_annotation_workbook.xlsx` (+ CSV mirror) with 20 structured review columns and Excel dropdowns. **Reviewed so far: `0 / 400`.** Inter-annotator agreement: `[Pending human review]`.

## 6. Benchmark Selection
Spider 1.0 (primary cross-domain), BIRD Mini-Dev (noisy values/domain knowledge, subset only), CoSQL (multi-turn dialogues), WikiSQL (supporting single-table), Spider 2.0 (assessed, excluded for 8 GB CPU host). See [PHASE_10_BENCHMARK_INTEGRATION.md](./PHASE_10_BENCHMARK_INTEGRATION.md).

## 7. Baseline Configuration
Prompt-only `qwen2.5:1.5b` (`build_prompt_only_baseline_prompt`) with raw schema DDL, identical decoding settings, and identical Phase 5 SQL safety gate.

## 8. Proposed System Configuration
Complete Phases 0–9.1.1 architecture: Language Detection → Multilingual Normalization → Schema Intelligence & Confirmed Relationship Graph → Query Understanding → QueryIR → Query Planning → Prompt Builder → `qwen2.5:1.5b` → SQL Validation Gate → Read-Only SQLite Execution → Result Verification & Localized Explanation.

## 9. Ablation Configuration
7 configurations (`full`, `no_multilingual_norm`, `no_schema_linking`, `no_relationship_intel`, `no_query_ir`, `no_conversation_updates`, `prompt_only_baseline`) in `research/phase10/experiment_runner.py`.

## 10. Evaluation Metric Definitions
Strictly separated Groups A–K (EM, EX, official test-suite, valid SQL, gate acceptance, conditional execution success, semantic EX, schema-linking P/R/F1, conversational turn accuracy, multilingual macro/per-language EX, latency/RAM/tokens) defined in [PHASE_10_EVALUATION_PROTOCOL.md](./PHASE_10_EVALUATION_PROTOCOL.md).

## 11. Experimental Results

### 11.1 Preliminary Engineering Results (Phase 7.1 — NOT Held-Out Phase 10 Findings)
*(Measured previously on `n=24` single-turn Group 1 examples + `8` Group 2 dialogue turns, `qwen2.5:1.5b`, `num_ctx=4096`; preserved in `phase7_1_live_multilingual_results.json`, SHA-256 `e12dc0ee...`)*
- Language detection: `24/24` (`100.0%`)
- Gate acceptance: `24/24` (`100.0%`)
- Keyed execution accuracy: `20/24` (`83.34%` macro; `en=66.67%`, `te=100.0%`, `mixed=66.67%`, `transliterated_te=100.0%`)
- Strict unchanged full-result match: `14/24` (`58.34%` macro)
- Group 2 cross-language conversation turns: `8/8` (`100.0%`)
- Mean live CPU inference latency: `24.81 s` (`en=16.67 s`, `te=15.74 s`, `mixed=29.12 s`, `transliterated_te=37.71 s`)

### 11.2 Held-Out Phase 10 Results (Main Comparison Table)

| System / Mode | `n` (`test_30`) | EM | Valid SQL | Gate Accepted | Exec Success | Semantic EX | Clustered 95% CI | Median / P95 Latency |
|---|---:|---:|---:|---:|---:|---:|---|---|
| `prompt_only_baseline` | `[Pending]` | `[Pending live evaluation]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` |
| `full` | `[Pending]` | `[Pending live evaluation]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` |
| `no_multilingual_norm` | `[Pending]` | `[Pending live evaluation]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` |
| `no_schema_linking` | `[Pending]` | `[Pending live evaluation]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` |
| `no_relationship_intel` | `[Pending]` | `[Pending live evaluation]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` |
| `no_query_ir` | `[Pending]` | `[Pending live evaluation]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` |
| `no_conversation_updates` | `[Pending]` | `[Pending live evaluation]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` | `[Pending]` |

### 11.3 External Benchmark Results

| Benchmark | Split (`n`) | Official Metric | Result |
|---|---|---|---|
| Spider 1.0 | `dev` | Test-Suite EX / ESM | `[Pending live evaluation]` |
| BIRD Mini-Dev | `mini-dev` (`500`) | EX / VES | `[Pending live evaluation]` |
| CoSQL | `dev` | QM / IM | `[Pending live evaluation]` |
| WikiSQL | `dev` (sampled) | LF / EX | `[Pending live evaluation]` |

### 11.4 Literature-Reported Reference Results
*No external literature numbers are inserted without verified citation lookup.* `[To be populated from verified primary papers during manuscript writing]`

## 12. Statistical Analysis
`[Pending live evaluation]` — will report Wilson 95% CIs, intent-clustered bootstrap 95% CIs (`2,000` resamples, `seed=42`), and exact two-sided McNemar tests (`full` vs `prompt_only_baseline` and each ablation).

## 13. Error Analysis
`[Pending live evaluation]` — categorized across the 18-class taxonomy in `research/phase10/error_categorizer.py` with owner (`architecture | model | dataset | evaluator`).

## 14. Performance Analysis
`[Pending live evaluation]` — preliminary Phase 7.1 CPU latency baseline averaged `24.81 s` per query (`qwen2.5:1.5b`, CPU-only). Full P50/P95, token count, and peak RAM measurements pending live execution.

## 15. Limitations
1. Current dataset contains `400/400` unreviewed records plus `36` audited quality issues (follow-up fragments, `previous_scope` pseudo-table, duplicate `grouped_count` intents, `1` mis-tagged `mixed` row).
2. Live Qwen `qwen2.5:1.5b` evaluation and official external benchmark runs remain pending on an Ollama-enabled host.
3. Hardware ceiling: CPU-only `8 GB` RAM restricts model size and throughput.
4. No fine-tuning performed.

## 16. Threats to Validity
- **Internal:** Small CPU model nondeterminism/prompt sensitivity; potential single-reviewer annotation bias if two reviewers are unavailable.
- **Construct:** Standalone SQL parsing fails for multi-turn fragments (`intent_096..100`); exact-match under-credits valid paraphrases.
- **External:** Template-generated custom corpus may not capture full dialectal diversity of natural Telugu speakers; Spider/BIRD Mini-Dev generalizability pending execution.

## 17. Reproducibility Details
- Git commit: `cd2e0923bee941b5b2d82fe59a18508ef325103d` (`main`)
- Original dataset SHA-256: `9f643164e039250f784a00e8e2502205b9177e5d674f5e8096ff0676736a0472`
- Derived 70/30 split hash: `9e96ad7fd8ca517d1795053b888a4d91f288f37d47663c542302975d7ef5243a`
- Harness unit tests: `research/phase10/tests/test_phase10_harness.py` (`7/7` pass, synthetic only)

## 18. Conclusions
`[Pending live evaluation and human dataset validation]` — The reproducible evaluation harness, dataset audit, annotation workflow, and statistical/failure analysis pipeline are complete and verified. Definitive research claims must await human annotation and live `qwen2.5:1.5b` benchmark execution.
