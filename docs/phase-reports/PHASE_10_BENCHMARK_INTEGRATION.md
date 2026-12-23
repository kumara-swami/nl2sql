# Phase 10 — External Benchmark Integration & Suitability Assessment

**Implementation:** `research/phase10/benchmark_adapters.py`  
**Status:** Adapters & protocol specifications ready; **no external benchmark datasets downloaded or executed** (avoids large downloads on CPU-constrained 8 GB host; live Qwen unavailable). **Zero benchmark scores are fabricated or claimed.**

---

## 1. Benchmark Comparison Matrix

| Benchmark | Official Source | Version | License | Recommended Split | Official Metric | 8 GB CPU Feasibility | Phase 10 Status |
|---|---|---|---|---|---|---|---|
| **Spider 1.0** | `https://yale-lily.github.io/spider` | `1.0` | CC BY-SA 4.0 | `dev` (`1,034` questions / `20` DBs; test hidden) | Exact Set Match + Test-Suite EX (`test-suite-sql-eval`) | Feasible (~`100 MB` DBs; full CPU run ~`4–9 h` on `qwen2.5:1.5b`) | **Adapter ready; not downloaded** |
| **Spider 2.0** | `https://spider2-sql.github.io/` | `2.0` (`lite`/`snow`) | CC BY-SA 4.0 | Assessment only | Official Spider 2.0 evaluator | **Low feasibility** (cloud warehouses BigQuery/Snowflake, huge SQL contexts) | **Assessed; excluded from CPU host** |
| **BIRD (Mini-Dev)** | `https://bird-bench.github.io/` | Mini-Dev (`500` SQLite) | CC BY-SA 4.0 | Mini-Dev SQLite subset *(never claim full BIRD score!)* | Execution Accuracy (`EX`) + Valid Efficiency Score (`VES`) | Mini-Dev feasible (~`0.5–1.5 GB`); full BIRD (`>30 GB`) **infeasible** | **Adapter ready; not downloaded** |
| **CoSQL** | `https://yale-lily.github.io/cosql` | `1.0` (`sql_state_tracking`) | CC BY-SA 4.0 | `dev` (~`293` dialogues / ~`1,007` turns) | Question Match (`QM`) & Interaction Match (`IM`) | Feasible with Spider SQLite DBs (prioritize stratified dialogue subset) | **Adapter ready; not downloaded** |
| **WikiSQL** | `https://github.com/salesforce/WikiSQL` | `1.1` | BSD-3-Clause | Sampled single-table `dev` (supporting only) | Logical Form (`LF`) + Execution Accuracy (`EX`) | Highly feasible | **Supporting only; not downloaded** |

---

## 2. Strict Comparability & Hygiene Rules

1. **Never mix Spider 1.0 and Spider 2.0 results** — completely different task settings, SQL dialects, and context lengths.
2. **Never claim full-BIRD accuracy** from a Mini-Dev subset; label every subset run explicitly with its exact sample size (`n`).
3. **Always execute official evaluator scripts** (`evaluation.py`, `test-suite-sql-eval`, CoSQL official script, BIRD EX/VES) when claiming official benchmark comparability.
4. **Preserve benchmark ground truth verbatim** (`build_spider_record_template` maps fields only without rewriting SQL).
5. **Respect licenses** (CC BY-SA 4.0 attribution; BSD-3-Clause; do not redistribute raw restricted test sets inside Git).

---

## 3. Blockers to Execution

1. Ollama / `qwen2.5:1.5b` unavailable on this host (**Phase 8.2 blocker**).
2. Official benchmark archives and evaluator scripts have not been downloaded to this workspace (requires user-approved download on a host with sufficient disk and runtime budget).
