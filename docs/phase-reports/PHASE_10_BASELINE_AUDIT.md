# Phase 10 — Repository & Evaluation Baseline Audit

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Audit Date:** 2026-12-23  
**Git Branch / Commit:** `main` @ `cd2e0923bee941b5b2d82fe59a18508ef325103d` (Phase 0–9.1.1 completed in working tree; `54` modified/untracked files prior to Phase 10)  
**Pre-Phase-10 Research Input Backup:** `backups/phase10_research_inputs_backup/` (`SHA256SUMS.txt`)

---

## 1. Current Hardware & Runtime Environment

| Component | Project Baseline Note | Actual Current Host Verified |
|---|---|---|
| CPU | Intel i5 13th Gen (project laptop) | **`12th Gen Intel(R) Core(TM) i5-12500`** |
| RAM | 8 GB | **`7.69 GB` usable** (~8 GB) |
| GPU | None (CPU only) | None |
| Python | `backend/venv` | Python `3.13.9` (`requirements.txt` + `httpx==0.28.1`) |
| Ollama / `qwen2.5:1.5b` | Required for live experiments | **UNAVAILABLE** (`ollama` absent from `PATH`; `http://localhost:11434/api/tags` timed out) |

---

## 2. Baseline Asset Hashes (Preserved Unchanged)

| Artifact | SHA-256 | Status |
|---|---|---|
| `backend/evaluation/datasets/english_telugu_nl2sql.jsonl` | `9f643164e039250f784a00e8e2502205b9177e5d674f5e8096ff0676736a0472` | Unchanged (matches Phase 7.1) |
| `phase7_1_live_multilingual_results.json` | `e12dc0eed6f6b46436865480bde85dc4726f43cf7a533fd41e07a7d95e014379` | Unchanged |
| `backend/databases/nl_to_sql.db` | N/A (`0`-byte test artifact from `2026-12-23 14:05:23`) | Empty artifact — NOT production DB |
| Phase 7.1 protected source files (`25/25`) | Verified against `backups/phase9_baseline_hashes_20261223_135721.txt` | `0` mismatches |

---

## 3. Existing Evaluation Components & Preliminary Results

- **Production Evaluator (`backend/evaluation/evaluator.py`):** Provides `EvaluationRecord` and `QueryEvaluator`, strictly separating `unit`, `fakellm`, `live_qwen`, and `benchmark` modes and preventing validation-rejected SQL from counting as gate-accepted or execution-accurate. Left unmodified during Phase 10.
- **Custom Dataset (`backend/evaluation/datasets/english_telugu_nl2sql.jsonl`):** `400` records (`100` `intent_id` groups × `4` languages: `en`, `te`, `mixed`, `transliterated_te`), `18` categories, `8` schema labels, pre-existing split `dev=52` intents (`208` records) / `test=48` intents (`192` records), `validation_status: "unvalidated"` on all `400/400` records.
- **Preliminary Phase 7.1 Results (NOT final Phase 10 research findings):**
  - `n = 24` single-turn Group 1 examples (`6` per language), `qwen2.5:1.5b`, `num_ctx=4096`:
    - Language detection: `24/24` (`100.0%`)
    - Validation-gate acceptance: `24/24` (`100.0%`)
    - Keyed execution accuracy: `20/24` (`83.34%` macro)
    - Strict unchanged full-result match: `14/24` (`58.34%` macro)
    - Example F (`HAVING SUM(sales) > 10000`): `4/4`
  - Group 2 two cross-language conversations: `8/8` turns (`100.0%` conversational update accuracy).
  - Average live CPU inference latency: `24.81 s` (`en=16.67 s`, `te=15.74 s`, `mixed=29.12 s`, `transliterated_te=37.71 s`).
- **Model Configuration (`backend/llm/qwen_client.py`):** `model_name="qwen2.5:1.5b"`, `base_url="http://localhost:11434"`, `num_ctx=4096`, `keep_alive="15m"`, `timeout=120`. No fine-tuning has been performed.
- **Existing External Benchmark Integrations:** None downloaded or executed yet in the repository; Phase 10 adds adapters and evaluation specs under `research/phase10/benchmark_adapters.py`.

---

## 4. Reproducibility Limitations Identified

1. **Ollama absent on current host:** Live `qwen2.5:1.5b` evaluation and prompt-only baseline comparison cannot execute until run on a host with Ollama + `qwen2.5:1.5b`.
2. **Unvalidated dataset:** All `400` custom English–Telugu records lack independent human review and pre-computed `expected_rows`.
3. **Production DB absent in clone:** Original `hospital` / `hospital_data_1` database (`49,152` bytes) is gitignored and absent on this clone.
4. **Prior results (`phase7_1_live_multilingual_results.json`)** evaluated a `24`-item engineering sample, not the full held-out split.
