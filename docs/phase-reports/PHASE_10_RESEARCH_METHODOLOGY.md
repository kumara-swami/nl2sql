# Phase 10 — Research Methodology & Questions

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Status:** Methodology finalized; live execution pending Ollama availability and human dataset validation

---

## 1. Research Questions (Pre-Registered)

- **RQ1 — Text-to-SQL Correctness:** How accurately does the proposed pipeline translate natural-language questions into executable, semantically correct SQLite queries compared with a prompt-only `qwen2.5:1.5b` baseline?
- **RQ2 — Multilingual Performance:** How consistently does the system process English (`en`), Telugu Unicode (`te`), mixed English–Telugu (`mixed`), and transliterated Telugu (`transliterated_te`)?
- **RQ3 — Conversational Context:** How effectively does the system interpret multi-turn follow-up queries and preserve active filters, projections, aggregations, grouping, and dialogue state?
- **RQ4 — Architectural Contribution:** What is the measurable marginal effect of multilingual normalization, schema linking, relationship intelligence, QueryIR planning, and conversation updates (via isolated ablations)?
- **RQ5 — Reliability & Efficiency:** What are the inference latency (median, P95), end-to-end latency, SQL execution latency, prompt token footprint, peak RAM, and CPU utilization on CPU-constrained hardware (~8 GB RAM, no GPU)?
- **RQ6 — Safe Execution:** How effectively does `SQLValidationGate` + read-only SQLite execution distinguish valid, syntactically invalid, unsafe/destructive, and semantically incorrect generated SQL?

---

## 2. Pre-Experimental Hypotheses (NOT Established Claims)

| ID | Hypothesis (Testable) | Null Hypothesis (`H0`) | Primary Evidence |
|---|---|---|---|
| **H1** | Full pipeline achieves higher semantic execution accuracy than prompt-only `qwen2.5:1.5b` under identical model/schema/prompt budget | No accuracy difference (`Δ = 0`) | Paired exact McNemar test + clustered bootstrap 95% CI |
| **H2** | Multilingual normalization reduces cross-language accuracy gap between `en` and `{te, mixed, transliterated_te}` compared to removing normalization | Removal has no effect on non-English accuracy | Per-language EX & ablation Δ |
| **H3** | Structured QueryIR + relationship intelligence reduce missing/incorrect `JOIN` and `WHERE`/`HAVING` errors | No reduction in error rate | Failure taxonomy comparison (`full` vs `no_query_ir` / `no_relationship_intel`) |
| **H4** | Persistent conversation IR updates achieve higher turn-level accuracy than stateless prompting on multi-turn dialogues | No turn-level accuracy improvement | Conversational turn accuracy + CoSQL QM/IM |
| **H5** | Validation gate rejects 100% of unsafe/destructive SQL statements while incurring bounded latency overhead | Gate admits unsafe SQL or adds unbounded latency | Phase 5 security suite + live gate/execution logs |

---

## 3. Experimental Controls & Hygiene

1. **No fine-tuning:** Base `qwen2.5:1.5b` (via Ollama) is evaluated zero-shot/prompted; no training claim is made.
2. **Strict split separation:** Prompt engineering/debugging occurs strictly on `dev` (`70` intents / `280` records). Held-out `test` (`30` intents / `120` records) is locked until human annotation completes.
3. **Identical baseline conditions:** Same model tag/digest, temperature (`0.0`), `num_ctx` (`4096`), seed (`42`), question order, database snapshot, and **identical read-only SQL validation/execution controls** for both baseline and full pipeline.
4. **No FakeLLM substitution:** Harness unit tests (`research/phase10/tests/test_phase10_harness.py`) are strictly segregated from live Qwen research measurements.
5. **Statistical rigor:** Because 4 translations share one underlying `intent_id`, 95% CIs use **intent-clustered bootstrap** (`2,000` resamples, `seed=42`) alongside Wilson binomial CIs and exact two-sided McNemar paired tests.
