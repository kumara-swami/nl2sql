# Phase 10 — Human Annotation Guidelines

**Editable Workbook:** `research/phase10/annotations/english_telugu_annotation_workbook.xlsx` (plus CSV mirror `english_telugu_annotation_sheet.csv`)  
**Total Records:** `400` (`100` canonical intents × `4` languages)  
**Current Review Status:** **`0 / 400` human-reviewed** (all rows strictly initialized to `unreviewed`)

---

## 1. Reviewer Verification Checklist

For every row in the `Annotations` sheet, the human reviewer must independently verify:

1. **Translation Validity (`valid | invalid | needs_edit | n_a`):**
   - For `te` (Telugu Unicode): natural, grammatical Telugu preserving exact entities, numbers, operators, and intent.
   - For `mixed`: authentic Telugu–English code-switching containing both Telugu Unicode and English technical/schema terms.
   - For `transliterated_te`: natural Romanized Telugu with zero Telugu Unicode characters.
2. **Intent Correctness:** Does the natural-language question unambiguously express the intended database operation?
3. **SQL Correctness:** Does `Expected SQL` faithfully match the question's filters, aggregations, `GROUP BY`, `HAVING`, `JOIN`, `ORDER BY`, and `LIMIT`? *(For `intent_096`–`intent_100` follow-up fragments, flag `needs_edit` and specify the required prior-turn context.)*
4. **Schema Correctness:** Do all referenced tables and columns actually exist in the associated database schema?
5. **Expected Execution & Result Correctness:** Does the query execute cleanly on SQLite, and do its returned rows match independently calculated manual results?
6. **Ambiguity (`unambiguous | ambiguous_clarify | underspecified`):** Mark whether the system should ask for clarification instead of inventing a query (e.g., missing filter/metric or ambiguous pronoun).
7. **Duplicate Handling:** Flag exact duplicate questions identified in `PHASE_10_DATASET_QUALITY_AUDIT.md` (`intent_030/032/034/036`, `intent_038/040`, `intent_042/044`) in `Reviewer Notes`.

---

## 2. Allowed Validation States (`Annotator Decision`)

| State | Meaning |
|---|---|
| `unreviewed` | Default initial state — no human has checked this row yet |
| `human_validated` | Human reviewer verified question, translation, SQL, schema, and expected result |
| `disputed` | Reviewers disagree or intent/SQL equivalence is questionable (requires adjudication) |
| `corrected_pending_review` | Proposed fix drafted; awaits second review before promotion |
| `rejected` | Unusable record (exclude from final held-out test reporting, document count) |

**Strict Policy:** Never bulk-edit `unreviewed` to `human_validated`. Always fill `Validation Timestamp` (ISO-8601 date) and `Reviewer Notes` for every edited or rejected row.

---

## 3. Two-Reviewer Protocol & Single-Reviewer Disclosure

- **Held-out test split (`30` intents / `120` records):** Use **two independent fluent English–Telugu reviewers** where feasible. Record raw agreement and Cohen's κ on `Annotator Decision` and `Translation Validity`; resolve disagreements via adjudication (`Adjudication Status = adjudicated`).
- **If only one human reviewer is available:** Mark `Adjudication Status = single_reviewer` and explicitly disclose single-reviewer bias as a limitation / threat to validity in the final paper.

---

## 4. Current Annotation Progress Summary

- **Total rows:** `400`
- **`unreviewed`:** `400`
- **`human_validated`:** `0`
- **`disputed`:** `0`
- **`corrected_pending_review`:** `0`
- **`rejected`:** `0`
- **Inter-annotator agreement:** `[Pending human review]`
