# Phase 3.1 Completion Report – Relationship Persistence and Lifecycle Verification

## 1. Executive Summary

Phase 3.1 verified the end-to-end persistence, restart recovery, rejection enforcement, stale-invalidation lifecycle, declared foreign-key compatibility, workspace isolation, and multi-hop JOIN recovery of the Phase 3 Schema Intelligence layer across genuine FastAPI/Uvicorn operating-system process restarts.

During source auditing, two genuine edge-case defects were identified and resolved cleanly without redesigning Phase 3:
1. **Declared Foreign Key Status Degradation (`backend/storage/registry.py`):** In `DatasetRegistry.sync_discovered_relationships()`, adding rows or unrelated columns to a table carrying a `declared_foreign_key` changed its table fingerprint and caused the FK row to flip temporarily from `status="declared"` to `status="suggested"` on the first recovery sync. Fixed so active declared FKs verified in SQLite DDL never degrade into `suggested`, while dropped or altered-to-inferred FKs transition to `stale`.
2. **Explicit Stale Reconfirmation Path (`backend/storage/registry.py`, `backend/storage/schema_recovery.py`, `backend/main.py`):** Once a confirmed relationship transitioned to `status="stale"` following a schema change, `confirm_relationship()` rejected all confirmation calls unconditionally (`HTTP 409 StaleRelationshipError`) with no way for a user to explicitly reconfirm even when the relationship remained valid in the updated schema. Preserved `409` on blind `/confirm` calls (`reconfirm=False`), and added explicit `?reconfirm=true` (`allow_stale_reconfirm=True`) validation requiring active table presence, column presence, matching refreshed table fingerprints, and membership in `_all_discovered_ids`.

All **133/133** backend tests (`173.504s`, `0` failures, `0` errors), frontend `npm run lint`, frontend `npm run build` (`vite v8.3.0`, `87` modules, `646ms`), dual-process Uvicorn restart checks, and live `qwen2.5:1.5b` query execution against a recovered confirmed graph passed while leaving all original production data untouched.

---

## 2. Backup Verification & Production Preservation

- **Existing Backups Verified (`zipfile.testzip() -> None`):**
  - `data_phase2_prechange_uploads_20261217.zip` (`255,346` bytes, `40` files)
  - `source_baseline_20261217.zip` (`240,191` bytes, `147` files)
  - `source_phase1_prechange_20261217.zip` (`267,666` bytes, `157` files)
  - `source_phase1_1_prechange_20261217.zip` (`281,602` bytes, `161` files)
  - `source_phase1_1_2_prechange_20261217.zip` (`297,823` bytes, `164` files)
  - `source_phase2_prechange_20261217.zip` (`306,702` bytes, `166` files)
  - `source_phase2_2_prechange_20261217.zip` (`344,966` bytes, `175` files)
  - `source_phase3_prechange_20261218.zip` (`355,519` bytes, `178` files)
- **Phase 3.1 Pre-Change Snapshot Created:**
  - `backups/source_phase3_1_prechange_20261218.zip` (`400,971` bytes, `185` files, `testzip() -> None`).
- **Production Data Verified Untouched (Pre- & Post-Verification):**
  - `backend/databases/nl_to_sql.db` SHA-256: `269b1a0764b77c649819b40a5cb74d22b44d50a87c600bb3b895c7388d1d0e89` (`hospital`: `7` rows, `hospital_data_1`: `7` rows).
  - `backend/databases/registry.db`: `exists=False` (not created or mutated in production directory; all tests ran under isolated temp directories via `NL_TO_SQL_DATA_DIR`).
  - `backend/uploaded_datasets/`: `40` files, `380,629` bytes.

---

## 3. Relationship Registry Architecture (`registry.py`, `schema_recovery.py`)

- **Persistent Table (`relationships` in `registry.db` via SQLAlchemy Core `NullPool`):**
  - Columns: `relationship_id` (PK), `workspace_id` (FK -> `workspaces.workspace_id`), `source_table`, `source_column`, `target_table`, `target_column`, `relationship_type`, `cardinality`, `status`, `confidence_score`, `evidence_json`, `schema_fingerprint`, `source_table_fingerprint`, `target_table_fingerprint`, `confirmed_at`, `rejected_at`, `updated_at`.
  - Additive initialization (`MetaData.create_all`) is idempotent across repeated `DatasetRegistry.initialize()` calls (`test_01_registry_migration_safe_and_idempotent`).
- **Status Lifecycle & Recovery (`recover_workspace_state()`):**
  1. `declared`: SQLite-declared FKs discovered via SQLAlchemy `get_foreign_keys()`; `verified=True`. Included directly in `WorkspaceRelationshipGraph.approved_edges` (unless explicitly rejected).
  2. `suggested`: Multi-evidence inferred candidates discovered by `RelationshipDiscoveryEngine`; `verified=False`. Stored in `suggested_edges`, never automatic JOIN paths.
  3. `confirmed`: Persisted upon explicit confirmation (`POST /workspaces/{id}/relationships/{rel_id}/confirm` or confirmed conversational flow) with `confirmed_at` timestamp; included in `approved_edges`.
  4. `rejected`: Persisted upon rejection (`POST .../reject`) with `rejected_at` timestamp; stored in `rejected_edges`, preserved across restarts, excluded from `approved_edges`, and preserved across clean `sync_discovered_relationships()` calls unless underlying schema changes make it `stale`.
  5. `stale`: Assigned when participating tables disappear, relationships stop being discoverable, a declared FK constraint is dropped, or participating table fingerprints change for `confirmed`/`rejected` links. Excluded from `non_stale_rels`, `approved_edges`, and automatic JOIN planning (`schema_recovery.py` line 111).

---

## 4. Confirmation & Rejection Persistence Across Genuine Process Restarts

Verified in `test_05_two_process_confirm_reject_and_multihop_recovery` (`Phase31GenuineUvicornProcessTests`):

- **Process 1 (Uvicorn subprocess, isolated `NL_TO_SQL_DATA_DIR`, ephemeral loopback port):**
  - Created workspace `ws_life_basic` and uploaded 3 related CSVs without declared FKs (`clients.csv`, `orders.csv`, `regions.csv`).
  - Verified inferred candidates initially returned `status="suggested"`.
  - Confirmed `clients <-> orders` (`rel_d29875c9c8c7`) -> `HTTP 200`, `status="confirmed"`.
  - Rejected `regions <-> orders` (`rel_70687a98b695`) -> `HTTP 200`, `status="rejected"`.
  - Created workspace `ws_life_chain` and uploaded `customers.csv`, `orders.csv`, `order_items.csv`, `products.csv` without declared FKs; confirmed the 3 chain links (`rel_73dbf95ec229`, `rel_a6c3d00cfaa6`, `rel_449ce3b59ec1`).
  - Shut down Uvicorn cleanly via `terminate()` + `wait()` and verified `proc1.poll() is not None`.
- **Process 2 (Fresh Uvicorn OS process on same staging directory, distinct PID):**
  - Recovered `ws_life_basic` and `ws_life_chain` plus all uploaded tables (`GET /workspaces`, `GET /datasets`).
  - Confirmed `rel_d29875c9c8c7` retained `status="confirmed"`, identical `relationship_id`, preserved `confidence_score`, preserved `evidence`, and presence in `graph.approved_edges`.
  - Rejected `rel_70687a98b695` retained `status="rejected"` and exclusion from `graph.approved_edges`.
  - Querying the rejected pair (`POST /query` `"Show region_name and total across regions and orders"`) returned `HTTP 200`, `success=false`, `requires_clarification=true`, `clarification_type="disconnected_tables"`.
  - `QueryPlanner` on recovered Process 2 state produced `join.status="approved"` (`approved_path=[rel_d29875c9c8c7]`) for `clients + orders` and `join.status="disconnected"` (`approved_path=[]`) for `regions + orders`.

---

## 5. Schema Change & Stale Relationship Detection

Verified in `test_02_schema_change_stale_exclusion_and_explicit_reconfirm`:

- **Invalidation Granularity (`backend/database/schema_extractor.py`):**
  - `schema_fingerprint` per table (`tbl_fp`) is **table-level**: SHA-256[:16] over `table` name, `row_count`, and every column's `(name, type, primary_key)` tuple (while workspace `schema_fingerprint` covers sorted tables, `row_count`, columns, `pk`, and `fks`).
  - Consequently, adding/dropping/renaming *any* column, changing column types/PK constraints, or adding/removing rows on either participating table changes that table's fingerprint and transitions prior `confirmed`/`rejected` decisions on that pair to `status="stale"`. In-place value updates that leave DDL and row count identical do not trigger a fingerprint change unless they break discovery (`rel_id not in discovered_by_id`), in which case `sync_discovered_relationships()` still marks the row `stale` via `not still_discovered`.
- **Verified Lifecycle Behavior:**
  1. Confirmed `rel_64251136a1b6` (`accounts.acct_id <-> invoices.acct_id`) and recorded `schema_fingerprint`.
  2. Mutated schema (`ALTER TABLE accounts ADD COLUMN region TEXT`), cleared schema cache, and re-extracted schema -> fingerprint changed cleanly.
  3. Persisted confirmation transitioned to `status="stale"`, `graph.approved_count` dropped to `0`, and `QueryPlanner` refused automatic JOIN planning (`approved_path=[]`).
  4. Repeated `recover_workspace_state()` calls kept status `stale` (no automatic restoration).
  5. Plain `POST /workspaces/ws_stale/relationships/{rel_id}/confirm` returned `HTTP 409` (`StaleRelationshipError`).
  6. Explicit reconfirmation (`POST .../confirm?reconfirm=true`) re-verified table existence, column presence, refreshed fingerprints, and active discovery (`_all_discovered_ids`), restoring `status="confirmed"` and enabling JOIN planning again.
  7. After a breaking data mutation destroying key overlap (`UPDATE invoices SET acct_id = acct_id + 9000` + extra disjoint row), even `?reconfirm=true` returned `HTTP 409 Conflict` because the relationship was no longer discoverable.

---

## 6. Declared Foreign-Key Compatibility

Verified in `test_03_declared_fk_and_composite_key_compatibility`:

- Created `memberships(tenant_id, user_id, member_name)` with composite PK `(tenant_id, user_id)` and `audit_logs(log_id, tenant_id, user_id, action)` with declared composite FK `(tenant_id, user_id) REFERENCES memberships(tenant_id, user_id)`.
- Verified:
  - Extracted relationship had `relationship_type="declared_foreign_key"`, `status="declared"`, `is_composite=True`, `source_columns=["tenant_id", "user_id"]`, `target_columns=["tenant_id", "user_id"]`.
  - After adding a non-FK column (`ALTER TABLE audit_logs ADD COLUMN ip_addr TEXT`) and inserting a row, the declared FK stayed `status="declared"` and was **not** downgraded into an inferred `suggested` entry.
  - Across a fresh `DatasetRegistry` instance restart, the composite FK remained in `approved_edges`.
  - After recreating `audit_logs` without the `FOREIGN KEY` constraint, `sync_discovered_relationships()` transitioned the previously declared FK record to `status="stale"`.

---

## 7. Multi-Hop Path Recovery Across Genuine Restart

Verified in `test_05_two_process_confirm_reject_and_multihop_recovery` (`ws_life_chain`: `customers -> orders -> order_items -> products` uploaded purely as CSVs without declared FKs):

- After shutting down Uvicorn Process 1 and restarting fresh OS Process 2 (`GET /workspaces/ws_life_chain/relationships`), `graph.approved_count` equaled `3` and matched all 3 confirmed `relationship_id`s from Process 1.
- Running `QueryPlanner` (`"Show customer_name and product_name from customers and products"`) against Process 2's recovered `schema` and `relationship_graph` produced:
  - `join.status == "approved"`
  - `intermediate_tables == ["orders", "order_items"]`
  - `len(join.approved_path) == 3`, `len(join.join_predicates) == 3`
  - Predicates covering `customer_id`, `order_id`, and `product_id`, with zero rejected or stale edges.

---

## 8. API & Workspace Isolation Verification

Verified in `test_04_api_idempotence_and_cross_workspace_isolation` (`iso_a`, `iso_b`):
- Listing `GET /workspaces/iso_a/relationships` returned `suggested` candidates.
- Cross-workspace `POST /workspaces/iso_b/relationships/{rid}/confirm` and `/reject` returned `HTTP 403 Forbidden`.
- Nonexistent `rel_nonexistent` returned `HTTP 404 Not Found`.
- Repeated `POST .../confirm` and repeated `POST .../reject` calls were idempotent (`HTTP 200`), accurately toggling `graph.approved_count` (`1 <-> 0`) and `graph.rejected_count` (`0 <-> 1`).

---

## 9. Automated Tests & Frontend Checks

| Check | Command | Scope & Mocking | Result |
|---|---|---|---|
| Full Backend Suite | `backend\venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v` | All Phase 0–3.1 modules + `test_phase3_1_relationship_lifecycle.py`; `_MockFakeLLM`/`FakeLLM` in `/query` unit suites; real Uvicorn OS subprocess tests in Phase 2.2, 3, and 3.1 | **`Ran 133 tests in 173.504s — OK`** (`0` failures, `0` errors) |
| Frontend ESLint | `npm run lint` (`frontend/`) | Static lint across frontend React source | **PASS** (exit `0`) |
| Frontend Build | `npm run build` (`frontend/`) | Production Vite bundle (`vite v8.3.0`) | **PASS** (`87` modules transformed, `646ms`, exit `0`) |

---

## 10. Live Qwen (`qwen2.5:1.5b`) Restart Verification

Executed via isolated two-process script (`NL_TO_SQL_DATA_DIR` temp workspace `ws_live_31` with `customers.csv` and `orders.csv`, **no declared FKs**, **no FakeLLM**):

- **Process 1 (`PID 13416`, terminated `exit_code=1`):**
  - Ollama health: `connected=true`, `model_available=true`, `model="qwen2.5:1.5b"`.
  - Discovered `rel_8ad92208c469` (`orders.customer_id <-> customers.customer_id`, `status="suggested"`, `confidence_score=1.0`), confirmed via `POST .../confirm` -> `status="confirmed"`.
- **Process 2 (`PID 23856`, fresh OS Uvicorn process on same staging directory, terminated `exit_code=1`):**
  - Recovered `rel_8ad92208c469` in `confirmed` (`graph.approved_count=1`).
  - **Initial phrasing observed limitation (`task-867`):** `"Show customer names and their order totals"` planned the recovered confirmed JOIN (`orders.customer_id = customers.customer_id`) accurately (`join.status="approved"`), while `qwen2.5:1.5b` generated `SUM(orders.order_total) ... GROUP BY customers.customer_name, orders.order_total` (`42.496s`), which the existing non-aggregation semantic gate properly rejected without executing (`error: "Generated SQL could not pass validation..."`).
  - **Clean lookup query (`task-872`):** `"Show customer_name and order_total from customers and orders"` -> `HTTP 200`, `success=true`, `elapsed_s=12.933`:
    - **Planned JOIN:** `join.status="approved"`, `join_predicates=["orders.customer_id = customers.customer_id"]`.
    - **Generated SQL:**
      ```sql
      SELECT customers.customer_name, orders.order_total 
      FROM customers 
      JOIN orders ON customers.customer_id = orders.customer_id;
      ```
    - **Validation (`7/7` stages valid):** `syntax=true`, `schema=true`, `relationship=true`, `semantic=true`, `read_only=true`, `projection=true`, `aggregation=true`.

---

## 11. Files Modified and Created

| File | Action | Purpose |
|---|---|---|
| `backups/source_phase3_1_prechange_20261218.zip` | Created | Phase 3.1 pre-change backup (`400,971` bytes, `185` files, `testzip() -> None`) |
| `backend/storage/registry.py` | Modified | Kept active `declared_foreign_key` links from degrading into `suggested`, marked dropped FKs `stale`, and added gated `allow_stale_reconfirm` validation to `confirm_relationship()` |
| `backend/storage/schema_recovery.py` | Modified | Exposed `_all_discovered_ids` on recovered schema so stale reconfirmation only succeeds when currently discoverable |
| `backend/main.py` | Modified | Added `reconfirm: bool = Query(False)` option to `POST /workspaces/{workspace_id}/relationships/{relationship_id}/confirm` |
| `backend/tests/test_phase3_1_relationship_lifecycle.py` | Created | Added 5 end-to-end Phase 3.1 test groups (idempotent migration, stale detection + gated reconfirm, declared & composite FK lifecycle, API isolation, and genuine two-process Uvicorn restart + multi-hop recovery) |
| `docs/phase-reports/PHASE_3_1_COMPLETION_REPORT.md` | Created | Phase 3.1 verification and completion report |

---

## 12. Remaining Limitations

1. **Table-Level Stale Granularity:** Because `tbl_fp` hashes table name, row count, and all columns, inserting new rows or adding an unrelated column on an active dataset marks confirmed inferred relationships `stale` until explicitly reconfirmed (`?reconfirm=true`). Frontend `RelationshipPanel.jsx` only displays active non-stale relationships returned on `/query` clarifications; exposing a dedicated UI toggle for stale reconfirmation remains deferred to the Phase 8 frontend workspace UI pass.
2. **Small-Model Ambiguous Phrasing:** On 1.5B CPU inference, plural phrasing like `"order totals"` can still cause Qwen to hallucinate `SUM(...)` on a row-level lookup question, which the semantic validator safely blocks before execution.
3. **Out-of-Scope Backlog Unchanged:** Multilingual Telugu query processing / conversational DB persistence (Phase 4+) and chart visualization alignment remain scheduled for subsequent phases.

---

## 13. Phase 4 Readiness

**Verdict: READY FOR PHASE 4.**

All 9 Phase 3.1 acceptance criteria are verified: confirmed relationships and metadata persist across genuine OS process restarts, rejected relationships remain blocked, stale relationships are excluded from automatic JOIN planning and require explicit reconfirmation, declared and composite FKs remain compatible and tracked, multi-hop graph planning succeeds after restart, workspace isolation holds, `133/133` backend tests and frontend lint/build pass, live `qwen2.5:1.5b` executes against the recovered confirmed graph, and all original production data remains intact.
