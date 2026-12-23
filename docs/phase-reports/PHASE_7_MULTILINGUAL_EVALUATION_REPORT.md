# Phase 7 – Multilingual Evaluation Report

## 1. Evaluation Overview & Separation of Test Modes

To avoid mixing synthetic and live-model results, Phase 7 metrics are reported strictly separately across:

1. **Deterministic Unit, Convergence & FakeLLM API Suite** (`backend/tests/test_phase7_multilingual.py`, `28` tests; full backend suite `310/310` passing).
2. **Reproducible Multilingual Benchmark Artifact** (`backend/evaluation/datasets/english_telugu_nl2sql.jsonl`).
3. **Live CPU `qwen2.5:1.5b` (Ollama) Evaluation** in isolated temporary workspaces (`phase7_live_multilingual_eval.py`).

No Phase 7 tests or live runs modified `backend/databases/nl_to_sql.db`, `backend/uploaded_datasets/`, `backend.zip`, or prior backups.

---

## 2. Benchmark Dataset Composition (`english_telugu_nl2sql.jsonl`)

- **Total records:** `400` (`100` distinct parameterized intents × `4` language forms).
- **Languages (`language` field):** `en`, `te` (Telugu Unicode), `mixed` (Telugu-English code-switched), `transliterated_te` (Romanized Telugu).
- **Split hygiene:** Disjoint split by `intent_id` (`intent_001`–`intent_052` in `dev`; `intent_053`–`intent_100` in `test`), preventing cross-split paraphrase leakage.
- **Validation status:** Explicitly marked `"validation_status": "unvalidated"` in every record; templates were generated deterministically without external fluent native-speaker review.
- **Constructs covered:** Numeric filters, city/location filters & aliases, scalar and grouped aggregations (`COUNT`, `AVG`, `SUM`, `MIN`, `MAX`), Top-N ranking, ascending/descending sorting, `BETWEEN`, `OR` filters, `IS NULL`, `DISTINCT`, `GROUP BY ... HAVING`, multi-table `JOIN`, and conversational follow-ups.

---

## 3. Deterministic Offline & IR Convergence Results (`FakeLLM` / Unit)

| Check | Outcome |
|---|---|
| `test_phase7_multilingual.py` | **28 / 28 passed** |
| Complete backend test suite | **310 / 310 passed** (282 existing + 28 Phase 7) |
| Cross-language `QueryIR` equivalence (Examples A, B, C, D, F × 4 languages) | **20 / 20 aligned** (`required_tables`, `primary_intent`, `aggregations`, `group_by`, `having`, `where`, `order_by`, `limit`) |
| Multilingual API end-to-end (`FakeLLM`, Telugu + override + security block + follow-up) | **3 / 3 test classes passed** |

---

## 4. Live `qwen2.5:1.5b` (Ollama CPU) Evaluation — Group 1

**Configuration:** `model = qwen2.5:1.5b`, `num_ctx = 4096`, `temperature = 0`, isolated temporary SQLite workspaces (`stu_ws`, `ecom_ws` with confirmed `customers.customer_id = orders.customer_id`, `emp_ws`, `sales_ws`).

### Aggregate Metrics (`mode = "live_qwen"`, `n = 24`)

| Language | Count | Language Detection Accuracy | Valid SQL Rate | Strict GT Match Rate | Avg Ollama `inference_s` | Avg Non-Eval (`preprocessing + validation/retry`) `s` | Avg Total `s` |
|---|---:|---:|---:|---:|---:|---:|---:|
| `en` | 6 | 100.0% (`6/6`) | 100.0% (`6/6`) | 33.33% (`2/6`) | 21.17s | 13.71s | 34.87s |
| `mixed` | 6 | 100.0% (`6/6`) | 100.0% (`6/6`) | 33.33% (`2/6`) | 17.90s | 8.32s | 26.22s |
| `te` | 6 | 100.0% (`6/6`) | 100.0% (`6/6`) | 50.00% (`3/6`) | 20.32s | 3.53s | 23.84s |
| `transliterated_te` | 6 | 100.0% (`6/6`) | 100.0% (`6/6`) | 50.00% (`3/6`) | 20.97s | 3.78s | 24.75s |
| **Macro-Average / Overall** | **24** | **100.0%** | **100.0%** | **41.66% macro (`10/24` overall)** | **20.09s** | **7.33s** | **27.42s** |

*Note on timing:* On the very first call (`A-en`), `66.39s` non-eval time reflects initial Ollama CPU model load overhead; subsequent passing single-pass requests had `0.26s`–`6.18s` non-eval time (`<0.8s` typical). Failed cases that triggered `SQLCorrector` retry (e.g., Example F) report only the final attempt's `inference_s` in `ollama.elapsed_s`, shifting earlier retry generation time into `total_s - inference_s`.

### Per-Example Breakdown & Qualitative SQL Analysis

| Ex | Query Intent | `en` | `te` | `mixed` | `transliterated_te` | Observations |
|---|---|---|---|---|---|---|
| **A** | Students in `CSE` with `marks > 80` (`2` rows) | Exec OK (`2` rows: `department, marks`) | Exec OK (`2` rows: `department, marks, student_id`) | Exec OK (`2` rows: `department`) | Exec OK (`2` rows: `department, marks, student_id`) | All 4 produced valid `WHERE department = 'CSE' AND marks > 80` (`2` rows); strict GT script expected `name` when prompt said generic `"students"`. |
| **B** | Customers from `Visakhapatnam` (`2` rows) | **GT Match** (`2` rows) | **GT Match** (`2` rows) | **GT Match** (`2` rows) | **GT Match** (`2` rows) | All 4 languages generated identical `SELECT * FROM customers WHERE city = 'Visakhapatnam';`. |
| **C** | Average salary per department (`2` rows) | **GT Match** | **GT Match** | Exec OK (`AVG(salary)` without `department` in `SELECT`) | **GT Match** | `3/4` exact GT matches; `mixed` omitted group key column from `SELECT`. |
| **D** | Top 3 students by marks (`3` rows) | Exec OK (`3` rows: `marks, student_id ORDER BY marks DESC LIMIT 3`) | Exec OK (`3` rows: `marks, student_id`) | Exec OK (`3` rows: `marks, student_id`) | Exec OK (`3` rows: `marks, student_id`) | All 4 generated exact ranking logic (`ORDER BY dataset.marks DESC LIMIT 3`) identifying top-3 students (`1, 4, 2`); strict GT expected `name`. |
| **E** | Customers along with their orders (`4` rows, confirmed FK/relationship) | Hallucinated `WHERE city = 'Visakhapatnam'` (`2` rows) | **GT Match** (`4` rows) | **GT Match** (`4` rows) | **GT Match** (`4` rows) | All 3 Telugu variants joined `customers` and `orders` accurately; `en` Qwen output injected a sample city literal from schema samples. |
| **F** | Regions where total sales exceeds `10000` (`2` rows) | **Validation Rejected** (`WHERE sales > 10000`) | **Validation Rejected** (`WHERE sales > 10000`) | **Validation Rejected** (`WHERE sales > 10000`) | **Validation Rejected** (`WHERE sales > 10000`) | Normalized queries were correct (`show region(s) where total sales is greater than 10000.`), but live `qwen2.5:1.5b` failed to emit `GROUP BY region HAVING SUM(sales) > 10000` on single-table `dataset` and validation safely blocked the invalid SQL. |

**Important Finding:** Where live `qwen2.5:1.5b` under-performed on strict GT (`41.67%`), `8` of the `14` strict GT misses were projection-column strictness on generic `"students"` queries (`Example A` & `Example D` returning exact rows with `student_id`/`marks` instead of `name`), `4` were Qwen failing `HAVING` on Example F across **all** languages equally (including English), `1` (`C-mixed`) omitted group label in `SELECT`, and `1` (`E-en`) hallucinated a `WHERE` filter from schema sample values. Telugu Unicode, mixed, and transliterated Telugu matched or exceeded English execution accuracy (`50%` vs `33.3%` strict; identical normalization convergence).

---

## 5. Live `qwen2.5:1.5b` Evaluation — Group 2 (Multi-Turn Cross-Language Conversations)

### Conversation 1 (`stu_ws` — Students)

| Turn | User Question | Language | Follow-up? | Success | Generated SQL | Rows (Expected) | Notes |
|---:|---|---|---:|---:|---|---:|---|
| 1 | `"Show students in CSE department."` | `en` | `False` | **True** | `SELECT "dataset"."department" FROM dataset WHERE department = 'CSE'` | `3` (`3`) | Passed |
| 2 | `"వాళ్ళలో 80 కంటే ఎక్కువ మార్కులు వచ్చిన వాళ్ళు చూపించు."` | `te` | `True` | **True** | `SELECT dataset.department, dataset.student_id FROM dataset WHERE dataset.department = 'CSE' AND dataset.marks > 80;` | `2` (`2`) | Passed (cross-lingual EN→TE filter refinement) |
| 3 | `"వాళ్ళ సగటు మార్కులు ఎంత?"` | `te` | `True` | **True** | `SELECT AVG(dataset.marks) AS average_marks FROM dataset WHERE dataset.department = 'CSE' AND dataset.marks > 80;` | `1` (`1`) | Passed (cross-turn aggregation `87.5`) |
| 4 | `"CSE బదులుగా ECE చూపించు."` | `te` | `None` (failed) | **False** | `SELECT department, AVG(marks) ... WHERE department = 'CSE' AND marks > 80;` | `0` (`2`) | **Known limitation:** `"<old> బదులుగా <new>"` value-swap clause retained `'CSE'` filter and Turn 3 `AVG` projection, failing consistency validation (`80.69s`). |

### Conversation 2 (`ecom_ws` — Customers)

| Turn | User Question | Language | Follow-up? | Success | Generated SQL | Rows (Expected) | Notes |
|---:|---|---|---:|---:|---|---:|---|
| 1 | `"విశాఖపట్నంలో ఉన్న కస్టమర్లను చూపించు."` | `te` | `False` | **True** | `SELECT * FROM customers WHERE city = 'Visakhapatnam';` | `2` (`2`) | Passed |
| 2 | `"వారిలో ఎంత మంది ఉన్నారు?"` | `te` | `True` | **True** | `SELECT COUNT(*) FROM customers WHERE city = 'Visakhapatnam';` | `1` (`1`) | Passed (`2` customers) |
| 3 | `"Show Hyderabad instead."` | `en` | `None` (failed) | **False** | `SELECT * FROM customers WHERE city = 'Hyderabad';` | `0` (`1`) | Qwen generated exact `Hyderabad` SQL, but `IRUpdater` retained prior `COUNT(*)` aggregation from Turn 2, so `SQLValidationGate` rejected `SELECT *`. |
| 4 | `"Sort them by customer_name ascending."` | `en` | `None` (failed) | **False** | `None` | `0` (`1`) | Failed downstream because Turn 3 rejected invalid state update. |

- **Group 2 Summary:** `5 / 8` live cross-language multi-turn queries succeeded end-to-end (`3/4` Conv 1, `2/4` Conv 2). Core cross-lingual context transfer (`EN → TE` filter addition and `TE → TE` scoped aggregation) executed accurately; two concrete IR-update defects (explicit `COUNT(*)` persistence when switching back via `"Show X instead."`, and `"<old> బదులుగా <new>"` Telugu swap syntax) are identified clearly for targeted follow-up refinement.

---

## 6. Production Asset Integrity Verification

- `backend/databases/nl_to_sql.db` SHA-256 before evaluation: `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89`
- `backend/databases/nl_to_sql.db` SHA-256 after evaluation: `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89` (`production_db_preserved: true`)
