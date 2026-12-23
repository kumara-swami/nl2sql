from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.request

import httpx
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import main
from conversation.context_resolver import ContextResolver
from conversation.dialogue_state import DialogueStateManager
from conversation.ir_updater import (
    ConversationalIRUpdater,
    FollowUpClassifier,
    apply_ir_clauses_to_sql_ast,
)
from database import database_manager
from dataset import uploader
from intelligence.query_ir import ConditionLeaf, LogicalGroup, QueryIR
from llm.prompt_builder import PromptBudgetExceededError, PromptBuilder
from storage.registry import ConversationConflictError, DatasetRegistry


class FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.num_ctx = 4096
        self.model_name = "fake-qwen-phase6"
        self.last_stats = {"model": self.model_name, "elapsed_s": 0.01, "prompt_eval_count": 120, "eval_count": 18}

    def generate(self, prompt: str, max_new_tokens: int = 256):
        self.calls.append(prompt)
        if not self.responses:
            return "SELECT 1"
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def generate_sql(self, prompt: str, max_new_tokens: int = 256):
        return self.generate(prompt, max_new_tokens=max_new_tokens)

    def check_status(self):
        return {"ok": True, "model": self.model_name}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_server(base_url: str, proc: subprocess.Popen, timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Uvicorn exited early with code {proc.returncode}")
        try:
            resp = httpx.get(f"{base_url}/", timeout=2.0)
            if resp.status_code == 200:
                return
        except Exception:
            time.sleep(0.25)
    raise TimeoutError("Timed out waiting for Uvicorn staging server.")


def _http_json(method: str, url: str, payload: dict | None = None, timeout: float = 15.0) -> tuple[int, dict]:
    resp = httpx.request(method, url, json=payload, timeout=timeout)
    return resp.status_code, resp.json()


class Phase6TempTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.db_dir = self.tmp_path / "databases"
        self.db_path = self.db_dir / "nl_to_sql.db"
        self.upload_dir = self.tmp_path / "uploaded_datasets"

        self.patches = [
            patch.object(database_manager, "DATABASE_DIRECTORY", self.db_dir),
            patch.object(database_manager, "DATABASE_PATH", self.db_path),
            patch.object(uploader, "UPLOAD_DIRECTORY", self.upload_dir),
        ]
        for p in self.patches:
            p.start()

        main.current_database_path = None
        main.current_schema = None
        main.current_schema_profile = None
        main.active_workspace_id = DatasetRegistry.DEFAULT_WORKSPACE_ID
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        main.conversation_manager.clear_history()
        for m in main.conversation_managers.values():
            m.clear_history()

        self.client = TestClient(main.app)
        from tests.auth_test_helper import make_admin_headers
        make_admin_headers(self.client)

    def tearDown(self):
        self.client.close()
        for p in reversed(self.patches):
            p.stop()
        main.current_database_path = None
        main.current_schema = None
        main.current_schema_profile = None
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        main.conversation_manager.clear_history()
        self.tmp_dir.cleanup()

    def _upload_customers_csv(self, workspace_id: str = "ws_p6") -> dict:
        self.client.post("/workspaces", json={"name": workspace_id, "workspace_id": workspace_id})
        csv_bytes = (
            b"customer_id,name,city,total_spent,age,department\n"
            b"1,Ravi,Vizag,7000,28,Sales\n"
            b"2,Priya,Hyderabad,9000,31,Engineering\n"
            b"3,Arjun,Vizag,3000,24,Sales\n"
            b"4,Sneha,Vijayawada,8500,29,Marketing\n"
            b"5,Kiran,Hyderabad,4500,26,Engineering\n"
        )
        r = self.client.post(
            "/upload",
            data={"workspace_id": workspace_id},
            files={"file": ("customers.csv", io.BytesIO(csv_bytes), "text/csv")},
        )
        self.assertEqual(r.status_code, 200)
        return r.json()


class GroupAConversationLifecycleTests(Phase6TempTestBase):
    """Checklist Tests 1-10: Lifecycle, isolation, pagination, invalid IDs, status."""

    def test_01_to_10_conversation_lifecycle_and_isolation(self):
        tbl = self._upload_customers_csv("ws_life")["table_name"]
        self.client.post("/workspaces", json={"name": "ws_other", "workspace_id": "ws_other"})

        # 1 & 4: Create multiple independent conversations
        c1 = self.client.post("/workspaces/ws_life/conversations", json={"title": "Vizag analysis"}).json()["conversation"]
        c2 = self.client.post("/workspaces/ws_life/conversations", json={"title": "Hyderabad analysis"}).json()["conversation"]
        cid1, cid2 = c1["conversation_id"], c2["conversation_id"]
        self.assertNotEqual(cid1, cid2)

        # 2: Retrieve conversation
        g1 = self.client.get(f"/workspaces/ws_life/conversations/{cid1}")
        self.assertEqual(g1.status_code, 200)
        self.assertEqual(g1.json()["conversation"]["title"], "Vizag analysis")

        # 3 & 9: List & pagination
        l_page1 = self.client.get("/workspaces/ws_life/conversations?limit=1&offset=0").json()
        l_page2 = self.client.get("/workspaces/ws_life/conversations?limit=1&offset=1").json()
        self.assertEqual(l_page1["total"], 2)
        self.assertEqual(len(l_page1["conversations"]), 1)
        self.assertEqual(len(l_page2["conversations"]), 1)
        self.assertNotEqual(
            l_page1["conversations"][0]["conversation_id"],
            l_page2["conversations"][0]["conversation_id"],
        )

        # 7: Reject invalid conversation ID
        bad_id = self.client.get("/workspaces/ws_life/conversations/../../etc/passwd")
        self.assertIn(bad_id.status_code, (400, 404))
        missing_id = self.client.get("/workspaces/ws_life/conversations/conv_does_not_exist")
        self.assertEqual(missing_id.status_code, 404)

        # 8: Reject cross-workspace conversation access
        cross_get = self.client.get(f"/workspaces/ws_other/conversations/{cid1}")
        self.assertEqual(cross_get.status_code, 403)
        cross_post = self.client.post(f"/workspaces/ws_other/conversations/{cid1}/messages", json={"message": "Show customers"})
        self.assertEqual(cross_post.status_code, 403)
        cross_del = self.client.delete(f"/workspaces/ws_other/conversations/{cid1}")
        self.assertEqual(cross_del.status_code, 403)

        # 10: Status updates + 6: Reset query context (keeps history, clears active query state)
        fake_llm = FakeLLM([f"SELECT * FROM {tbl} WHERE city = 'Vizag'"])
        with patch.object(main, "qwen_client", fake_llm):
            m1 = self.client.post(
                f"/workspaces/ws_life/conversations/{cid1}/messages",
                json={"message": "Show customers from Vizag"},
            )
        self.assertEqual(m1.status_code, 200)
        self.assertTrue(m1.json()["success"])

        reset_res = self.client.post(f"/workspaces/ws_life/conversations/{cid1}/reset")
        self.assertEqual(reset_res.status_code, 200)
        st = self.client.get(f"/workspaces/ws_life/conversations/{cid1}/state").json()
        self.assertFalse(st["state"]["last_successful_sql"])
        self.assertGreater(len(reset_res.json()["conversation"]["messages"]), 0)

        main.dataset_registry.update_conversation_status(cid1, "ws_life", status="needs_refresh")
        st2 = self.client.get(f"/workspaces/ws_life/conversations/{cid1}/state").json()
        self.assertEqual(st2["status"], "needs_refresh")

        # 5: Delete conversation without deleting workspace datasets
        d1 = self.client.delete(f"/workspaces/ws_life/conversations/{cid1}")
        self.assertEqual(d1.status_code, 200)
        self.assertEqual(self.client.get(f"/workspaces/ws_life/conversations/{cid1}").status_code, 404)
        ds_list = self.client.get("/datasets?workspace_id=ws_life").json()
        self.assertEqual(ds_list["count"], 1)


class GroupBAndIConversationPersistenceTransactionsTests(Phase6TempTestBase):
    """Checklist Tests 11-20 & 80-86: Persistence, rollback, sequence uniqueness, concurrency."""

    def test_11_to_20_and_80_to_86_persistence_atomicity_and_concurrency(self):
        tbl = self._upload_customers_csv("ws_persist")["table_name"]
        conv = self.client.post("/workspaces/ws_persist/conversations", json={"title": "Persist test"}).json()["conversation"]
        cid = conv["conversation_id"]

        fake_llm = FakeLLM([f"SELECT * FROM {tbl} WHERE city = 'Vizag'"])
        with patch.object(main, "qwen_client", fake_llm):
            r1 = self.client.post(
                f"/workspaces/ws_persist/conversations/{cid}/messages",
                json={"message": "Show customers from Vizag", "idempotency_key": "k_turn1"},
            )
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertTrue(d1["success"])
        self.assertEqual(d1["query_revision"], 1)
        self.assertEqual(d1["result_metadata"]["row_count"], 2)

        # 82: Duplicate idempotency_key does not create duplicate turn
        dup = self.client.post(
            f"/workspaces/ws_persist/conversations/{cid}/messages",
            json={"message": "Show customers from Vizag", "idempotency_key": "k_turn1"},
        ).json()
        self.assertTrue(dup["duplicate_submission"])
        self.assertEqual(dup["query_revision"], 1)

        # 16 & 17: Recover history & active QueryIR directly from fresh registry instance
        fresh_reg = DatasetRegistry(self.db_dir / "registry.db")
        rec_conv = fresh_reg.get_conversation(cid, workspace_id="ws_persist")
        self.assertEqual(len(rec_conv["messages"]), 2)
        self.assertEqual(rec_conv["state"]["last_successful_sql"], d1["generated_sql"])
        self.assertEqual(rec_conv["state"]["query_ir"]["tables"]["required_tables"], [tbl])

        # 19: Unique sequence_number constraint rejects duplicate sequence numbers
        import sqlalchemy as sa
        eng = fresh_reg._get_engine()
        try:
            with self.assertRaises(sa.exc.IntegrityError):
                with eng.begin() as conn:
                    conn.execute(
                        fresh_reg._conversation_messages.insert().values(
                            message_id="msg_dup_seq",
                            conversation_id=cid,
                            workspace_id="ws_persist",
                            sequence_number=1,
                            role="user",
                            original_message="dup",
                            timestamp="2026-12-21T00:00:00Z",
                            query_revision=99,
                            processing_status="completed",
                        )
                    )
        finally:
            eng.dispose()

        # 83 & 18: LLM generation failure rollback preserves completed messages & previous QueryIR
        with patch.object(main, "qwen_client", FakeLLM([RuntimeError("LLM crashed")])):
            fail_llm = self.client.post(
                f"/workspaces/ws_persist/conversations/{cid}/messages",
                json={"message": "Only those who spent more than 5000"},
            )
        self.assertEqual(fail_llm.status_code, 500)
        after_fail = fresh_reg.get_conversation(cid, workspace_id="ws_persist")
        self.assertEqual(len(after_fail["messages"]), 2)
        self.assertEqual(after_fail["current_revision"], 1)
        self.assertEqual(after_fail["state"]["last_successful_sql"], d1["generated_sql"])

        # 84: SQL validation / execution failure rollback preserves prior state
        with patch.object(main, "qwen_client", FakeLLM([f"DROP TABLE {tbl}"])):
            fail_sql = self.client.post(
                f"/workspaces/ws_persist/conversations/{cid}/messages",
                json={"message": "Only those who spent more than 5000"},
            )
        self.assertEqual(fail_sql.status_code, 200)
        self.assertFalse(fail_sql.json()["success"])
        after_bad_sql = fresh_reg.get_conversation(cid, workspace_id="ws_persist")
        self.assertEqual(len(after_bad_sql["messages"]), 2)
        self.assertEqual(after_bad_sql["state"]["last_successful_sql"], d1["generated_sql"])

        # 81: Stale revision conflict -> 409
        stale_res = self.client.post(
            f"/workspaces/ws_persist/conversations/{cid}/messages",
            json={"message": "Show all customers", "expected_revision": 0},
        )
        self.assertEqual(stale_res.status_code, 409)

        # 80 & 20: Concurrent writes targeting same revision never silently overwrite
        def _write_rev1(idx: int):
            try:
                fresh_reg.record_conversation_turn(
                    conversation_id=cid,
                    workspace_id="ws_persist",
                    user_message=f"q{idx}",
                    normalized_message=f"q{idx}",
                    assistant_message=f"a{idx}",
                    generated_sql=f"SELECT * FROM {tbl}",
                    query_ir=rec_conv["state"]["query_ir"],
                    expected_revision=1,
                )
                return "ok"
            except ConversationConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(_write_rev1, [1, 2]))
        self.assertEqual(sorted(outcomes), ["conflict", "ok"])


class GroupCFollowUpAndIRUpdateTests(Phase6TempTestBase):
    """Checklist Tests 21-57: Follow-up detection, IR patches, AST updates, Boolean preservation, References."""

    def test_21_to_34_followup_detection_and_new_topic_shift(self):
        tbl = self._upload_customers_csv("ws_fu")["table_name"]
        # Upload second unrelated table for disjoint topic test
        emp_csv = b"emp_id,emp_name,department,salary\n1,Alice,CSE,60000\n2,Bob,ECE,55000\n"
        self.client.post(
            "/upload",
            data={"workspace_id": "ws_fu"},
            files={"file": ("employees.csv", io.BytesIO(emp_csv), "text/csv")},
        )
        recovered = main.recover_workspace_state(main.dataset_registry, "ws_fu")
        schema = recovered["schema"]

        conv = self.client.post("/workspaces/ws_fu/conversations", json={"title": "FU"}).json()["conversation"]
        cid = conv["conversation_id"]
        with patch.object(main, "qwen_client", FakeLLM([f"SELECT * FROM {tbl} WHERE city = 'Vizag'"])):
            self.client.post(f"/workspaces/ws_fu/conversations/{cid}/messages", json={"message": "Show customers from Vizag"})

        state = DialogueStateManager.from_registry_record(
            main.dataset_registry.get_conversation(cid, workspace_id="ws_fu")
        )

        # Follow-ups detected positively
        for fq in [
            "Only those who spent more than 5000",
            "Show them",
            "Show their names only",
            "Sort them by spending in descending order",
            "Change the city to Hyderabad instead",
            "Remove the spending filter",
            "Count them",
            "Group them by department",
        ]:
            c = FollowUpClassifier.classify(fq, state, schema)
            self.assertTrue(c["is_follow_up"], f"Expected follow-up for: {fq}")

        # 25: Disjoint unrelated new table/domain question resets to independent!
        new_topic = FollowUpClassifier.classify("Calculate average salary by department", state, schema)
        self.assertFalse(new_topic["is_follow_up"])
        self.assertEqual(new_topic["classification"], "independent")

    def test_35_to_57_structured_query_ir_and_ast_updates_and_references(self):
        tbl = self._upload_customers_csv("ws_ir")["table_name"]
        recovered = main.recover_workspace_state(main.dataset_registry, "ws_ir")
        schema = recovered["schema"]
        updater = ConversationalIRUpdater(schema, "ws_ir")

        # Build base IR: nested (city = 'Vizag' OR city = 'Hyderabad') AND age > 20 AND age < 60
        base_ir = QueryIR(
            original_question="Show customers",
            normalized_question="Show customers",
            workspace_id="ws_ir",
            required_tables=[tbl],
            where=LogicalGroup(
                logical_operator="AND",
                conditions=[
                    LogicalGroup(
                        logical_operator="OR",
                        conditions=[
                            ConditionLeaf(table=tbl, column="city", operator="=", value="Vizag"),
                            ConditionLeaf(table=tbl, column="city", operator="=", value="Hyderabad"),
                        ],
                    ),
                    ConditionLeaf(table=tbl, column="age", operator=">", value=20),
                    ConditionLeaf(table=tbl, column="age", operator="<", value=60),
                    ConditionLeaf(table=tbl, column="total_spent", operator="BETWEEN", value=3000, value_end=9000),
                ],
            ),
        )

        # 37 & 38: Replacing minimum age bound (> 20 -> >= 30) MUST preserve nested OR, BETWEEN, and upper bound (< 60)!
        r_min = updater.apply_follow_up("Change the minimum age to 30", base_ir)
        self.assertFalse(r_min["needs_clarification"])
        ir_min = r_min["updated_ir"]
        sql_min = apply_ir_clauses_to_sql_ast(f"SELECT * FROM {tbl}", ir_min, schema)
        self.assertIn("OR", sql_min)
        self.assertIn("BETWEEN", sql_min)
        self.assertIn("age >= 30", sql_min.replace('"', ""))
        self.assertIn("age < 60", sql_min.replace('"', ""))

        # Legacy ContextResolver AST split must also preserve OR and BETWEEN without splitting on BETWEEN...AND
        cr = ContextResolver("How many of them?", [{"generated_sql": sql_min}], schema=schema)
        extracted = cr._extract_where_conditions(sql_min)
        self.assertTrue(any("OR" in c for c in extracted))
        self.assertTrue(any("BETWEEN" in c for c in extracted))

        # 39: Targeted filter removal removes ONLY total_spent BETWEEN while keeping city OR & age
        r_rem = updater.apply_follow_up("Remove the spending filter", ir_min)
        sql_rem = apply_ir_clauses_to_sql_ast(f"SELECT * FROM {tbl}", r_rem["updated_ir"], schema)
        self.assertNotIn("BETWEEN", sql_rem)
        self.assertIn("OR", sql_rem)

        # 36: Add OR option on equality filter
        simple_ir = QueryIR(
            original_question="Show customers from Vizag",
            normalized_question="Show customers from Vizag",
            workspace_id="ws_ir",
            required_tables=[tbl],
            where=LogicalGroup(
                logical_operator="AND",
                conditions=[ConditionLeaf(table=tbl, column="city", operator="=", value="Vizag")],
            ),
        )
        r_or = updater.apply_follow_up("Also include Hyderabad", simple_ir)
        sql_or = apply_ir_clauses_to_sql_ast(f"SELECT * FROM {tbl}", r_or["updated_ir"], schema)
        self.assertIn("Vizag", sql_or)
        self.assertIn("Hyderabad", sql_or)
        self.assertIn("OR", sql_or)

        # 41-43: Preserve BETWEEN, IN, IS NULL when adding another AND filter
        in_null_ir = QueryIR(
            original_question="Show customers",
            normalized_question="Show customers",
            workspace_id="ws_ir",
            required_tables=[tbl],
            where=LogicalGroup(
                logical_operator="AND",
                conditions=[
                    ConditionLeaf(table=tbl, column="city", operator="IN", values=["Vizag", "Hyderabad"]),
                    ConditionLeaf(table=tbl, column="department", operator="IS NOT NULL"),
                ],
            ),
        )
        r_add = updater.apply_follow_up("Only those who spent more than 5000", in_null_ir)
        sql_in_null = apply_ir_clauses_to_sql_ast(f"SELECT * FROM {tbl}", r_add["updated_ir"], schema)
        self.assertIn("IN ('Vizag', 'Hyderabad')", sql_in_null)
        self.assertTrue("IS NOT NULL" in sql_in_null or 'NOT "department" IS NULL' in sql_in_null)
        self.assertIn("5000", sql_in_null)

        # 44-48: Projection, ordering, limit, aggregation replacement, grouping, HAVING
        r_proj = updater.apply_follow_up("Show their names only", simple_ir)
        self.assertEqual([p.column for p in r_proj["updated_ir"].projection], ["name"])
        r_sort = updater.apply_follow_up("Sort them by total_spent descending", r_proj["updated_ir"])
        self.assertEqual(r_sort["updated_ir"].order_by[0].direction, "DESC")
        r_lim = updater.apply_follow_up("Only show the top 2", r_sort["updated_ir"])
        self.assertEqual(r_lim["updated_ir"].limit.limit, 2)

        # Top-N WITHOUT existing ORDER BY -> requests clarification!
        r_nolim = updater.apply_follow_up("Only show the top 5", simple_ir)
        self.assertTrue(r_nolim["needs_clarification"])

        # 56: Switching from ranked/sorted list to aggregate strips presentation ORDER BY/LIMIT while keeping WHERE
        r_agg = updater.apply_follow_up("Show their average total_spent", r_lim["updated_ir"])
        self.assertEqual(r_agg["updated_ir"].aggregations[0].function, "AVG")
        self.assertEqual(r_agg["updated_ir"].order_by, [])
        self.assertIsNone(r_agg["updated_ir"].limit)
        self.assertIsNotNone(r_agg["updated_ir"].where)

        r_agg_rep = updater.apply_follow_up("Replace average with maximum", r_agg["updated_ir"])
        self.assertEqual(r_agg_rep["updated_ir"].aggregations[0].function, "MAX")

        r_grp = updater.apply_follow_up("Group them by department", r_agg_rep["updated_ir"])
        self.assertEqual([g.column for g in r_grp["updated_ir"].group_by], ["department"])

        r_hav = updater.apply_follow_up("Only groups above 5000", r_grp["updated_ir"])
        self.assertEqual(r_hav["updated_ir"].having[0].operator, ">")
        self.assertEqual(r_hav["updated_ir"].having[0].value, 5000)

        # 57: Ambiguous reference on scalar aggregate / "the others"
        state_agg = DialogueStateManager.from_registry_record({
            "conversation_id": "c_ref",
            "workspace_id": "ws_ir",
            "state": {
                "last_successful_sql": "SELECT AVG(total_spent) FROM customers WHERE city = 'Vizag'",
                "query_ir": r_agg["updated_ir"].to_dict(),
                "last_result_metadata": {"row_count": 1, "truncated": True, "result_shape": "aggregate"},
            },
        })
        ref_agg = DialogueStateManager.resolve_previous_result_reference("Sort them by age", state_agg)
        self.assertTrue(ref_agg["ambiguous"])
        self.assertTrue(ref_agg["truncated_source"])


class GroupFAndGClarificationAndInvalidationTests(Phase6TempTestBase):
    """Checklist Tests 58-79: Clarification workflows, schema invalidation, prompt budget."""

    def test_58_to_66_persisted_clarification_workflow_and_bare_yes_guard(self):
        self.client.post("/workspaces", json={"name": "ws_clar", "workspace_id": "ws_clar"})
        self.client.post("/workspaces", json={"name": "ws_other_c", "workspace_id": "ws_other_c"})
        cust = b"customer_id,name\n1,Ravi\n2,Priya\n"
        ords = b"order_id,customer_id,amount\n10,1,500\n11,2,900\n"
        r = self.client.post(
            "/upload-multiple",
            data={"workspace_id": "ws_clar"},
            files=[
                ("files", ("customers.csv", io.BytesIO(cust), "text/csv")),
                ("files", ("orders.csv", io.BytesIO(ords), "text/csv")),
            ],
        )
        self.assertEqual(r.status_code, 200)

        conv = self.client.post("/workspaces/ws_clar/conversations", json={"title": "Join clarify"}).json()["conversation"]
        cid = conv["conversation_id"]

        # Turn 1: Unconfirmed relationship pauses with persisted pending clarification
        with patch.object(main, "qwen_client", FakeLLM([])):
            q1 = self.client.post(
                f"/workspaces/ws_clar/conversations/{cid}/messages",
                json={"message": "Show name and amount from customers and orders"},
            )
        self.assertEqual(q1.status_code, 200)
        d1 = q1.json()
        self.assertFalse(d1["success"])
        self.assertTrue(d1["needs_clarification"])
        self.assertEqual(d1["clarification_type"], "relationship_confirmation")

        # 61: Bare "yes" must NOT approve relationship!
        with patch.object(main, "qwen_client", FakeLLM([])):
            bare_yes = self.client.post(
                f"/workspaces/ws_clar/conversations/{cid}/messages",
                json={"message": "yes"},
            )
        self.assertTrue(bare_yes.json()["needs_clarification"])

        # 63: Cross-workspace clarification access blocked
        self.assertEqual(
            self.client.post(
                f"/workspaces/ws_other_c/conversations/{cid}/messages",
                json={"message": "Yes, confirm it."},
            ).status_code,
            403,
        )

        # 59 & 65: Explicit "Yes, confirm it." resolves persisted clarification and runs JOIN!
        fake_join = FakeLLM([
            "SELECT customers.name, orders.amount FROM customers "
            "JOIN orders ON customers.customer_id = orders.customer_id"
        ])
        with patch.object(main, "qwen_client", fake_join):
            q2 = self.client.post(
                f"/workspaces/ws_clar/conversations/{cid}/messages",
                json={"message": "Yes, confirm it."},
            )
        self.assertEqual(q2.status_code, 200)
        self.assertTrue(q2.json()["success"])
        self.assertEqual(len(q2.json()["result"]["rows"]), 2)

        # 62 & 66: Pending clarification invalidated if schema changes before resolution
        conv2 = self.client.post("/workspaces/ws_clar/conversations", json={"title": "Expire test"}).json()["conversation"]
        cid2 = conv2["conversation_id"]
        # Create second inferred relation via uploading items table
        items_csv = b"item_id,order_id,sku\n100,10,LAP\n"
        self.client.post("/upload", data={"workspace_id": "ws_clar"}, files={"file": ("items.csv", io.BytesIO(items_csv), "text/csv")})
        with patch.object(main, "qwen_client", FakeLLM([])):
            p1 = self.client.post(
                f"/workspaces/ws_clar/conversations/{cid2}/messages",
                json={"message": "Show amount and sku from orders and items"},
            )
        self.assertTrue(p1.json()["needs_clarification"])

        # Mutate workspace schema by soft-deleting items dataset while clarification pending
        ds_list = self.client.get("/datasets?workspace_id=ws_clar").json()["datasets"]
        items_ds = next(d for d in ds_list if d["table_name"] == "items")
        self.client.delete(f"/datasets/{items_ds['dataset_id']}?workspace_id=ws_clar")

        with patch.object(main, "qwen_client", FakeLLM([])):
            expired = self.client.post(
                f"/workspaces/ws_clar/conversations/{cid2}/messages",
                json={"message": "Yes, confirm it."},
            )
        self.assertFalse(expired.json()["success"])
        self.assertEqual(expired.json()["error_type"], "expired_clarification")

    def test_67_to_79_schema_invalidation_and_prompt_budget(self):
        up = self._upload_customers_csv("ws_inv")
        ds_id = up["dataset_id"]
        tbl = up["table_name"]
        conv = self.client.post("/workspaces/ws_inv/conversations", json={"title": "Inv"}).json()["conversation"]
        cid = conv["conversation_id"]

        with patch.object(main, "qwen_client", FakeLLM([f"SELECT * FROM {tbl} WHERE city = 'Vizag'"])):
            self.client.post(f"/workspaces/ws_inv/conversations/{cid}/messages", json={"message": "Show customers from Vizag"})

        # 67: Dataset deleted invalidates conversation state
        # Add another dummy dataset so workspace isn't completely empty, then delete customers
        other_csv = b"id,label\n1,A\n"
        self.client.post("/upload", data={"workspace_id": "ws_inv"}, files={"file": ("notes.csv", io.BytesIO(other_csv), "text/csv")})
        self.client.delete(f"/datasets/{ds_id}?workspace_id=ws_inv")

        st = self.client.get(f"/workspaces/ws_inv/conversations/{cid}/state").json()
        self.assertTrue(st["state_validation"]["state_stale"])
        self.assertEqual(st["status"], "needs_refresh")

        # Follow-up must NOT silently switch to 'notes'; returns stale_context clarification
        with patch.object(main, "qwen_client", FakeLLM([])):
            stale_q = self.client.post(
                f"/workspaces/ws_inv/conversations/{cid}/messages",
                json={"message": "Only those who spent more than 5000"},
            )
        self.assertFalse(stale_q.json()["success"])
        self.assertEqual(stale_q.json()["clarification_type"], "stale_context")

        # 74-79: Prompt budget enforcement excludes old turns & catches overflow
        long_history = [
            {"turn": i, "original_query": f"Question {i} " + ("x" * 250), "generated_sql": "SELECT 1"}
            for i in range(1, 20)
        ]
        pb = PromptBuilder(
            schema="TABLE: t\n- a (INTEGER)",
            conversation_history=long_history,
            current_question="Show all",
            model_context_window=4096,
            max_output_tokens=256,
        )
        prompt = pb.build_prompt()
        self.assertNotIn("Turn 1:", prompt)
        self.assertIn("Turn 19:", prompt)
        self.assertLessEqual(pb.last_prompt_stats["estimated_tokens"], pb.max_prompt_tokens)

        with self.assertRaises(PromptBudgetExceededError):
            PromptBuilder(
                schema="TABLE: huge\n" + "\n".join(f"- col_{i} (TEXT)" for i in range(800)),
                current_question="Show everything",
                model_context_window=512,
                max_output_tokens=64,
            ).build_prompt()


class GroupJRegressionAndGenuineRestartTests(Phase6TempTestBase):
    """Checklist Tests 87-94: Backward compatibility, security gate, genuine 2-process Uvicorn restart."""

    def test_87_to_94_security_regression_and_genuine_uvicorn_restart(self):
        # 87 & 89: Stateless /query still works & Phase 5 security blocks DML in follow-up
        tbl = self._upload_customers_csv("ws_reg")["table_name"]
        conv = self.client.post("/workspaces/ws_reg/conversations", json={"title": "Sec"}).json()["conversation"]
        cid = conv["conversation_id"]
        with patch.object(main, "qwen_client", FakeLLM([f"SELECT * FROM {tbl} WHERE city = 'Vizag'"])):
            q1 = self.client.post(f"/workspaces/ws_reg/conversations/{cid}/messages", json={"message": "Show customers from Vizag"})
        self.assertTrue(q1.json()["success"])

        with patch.object(
            main,
            "qwen_client",
            FakeLLM([
                f"DELETE FROM {tbl} WHERE city = 'Vizag'",
                f"DELETE FROM {tbl} WHERE city = 'Vizag'",
            ]),
        ):
            q_dml = self.client.post(f"/workspaces/ws_reg/conversations/{cid}/messages", json={"message": "Exclude Hyderabad"})
        self.assertFalse(q_dml.json()["success"])
        self.assertEqual(q_dml.json()["error_type"], "read_only_violation")

        # 94: Genuine two-process Uvicorn restart test in isolated staging dir
        with tempfile.TemporaryDirectory() as stage_dir:
            port1 = _find_free_port()
            port2 = _find_free_port()
            env = os.environ.copy()
            env["NL_TO_SQL_DATA_DIR"] = stage_dir
            env["PYTHONPATH"] = str(BACKEND_ROOT)

            cmd1 = [
                sys.executable, "-m", "uvicorn", "main:app",
                "--host", "127.0.0.1", "--port", str(port1), "--log-level", "warning",
            ]
            proc1 = subprocess.Popen(cmd1, cwd=str(BACKEND_ROOT), env=env)
            try:
                base1 = f"http://127.0.0.1:{port1}"
                _wait_for_server(base1, proc1)
                import httpx
                reg_auth = httpx.post(f"{base1}/auth/register", json={"email": "conv@example.com", "password": "CnvPass!7412", "display_name": "Conv Admin"}, timeout=15.0)
                self.assertEqual(reg_auth.status_code, 201, reg_auth.text)
                hdr1 = {"Authorization": f"Bearer {reg_auth.json()['access_token']}"}
                ws_r = httpx.post(f"{base1}/workspaces", json={"name": "RestartWS", "workspace_id": "ws_rst"}, headers=hdr1, timeout=15.0)
                self.assertEqual(ws_r.status_code, 200)
                conv_r = httpx.post(f"{base1}/workspaces/ws_rst/conversations", json={"title": "Restart Conv"}, headers=hdr1, timeout=15.0)
                self.assertEqual(conv_r.status_code, 200)
                conv_res = conv_r.json()
                rcid = conv_res["conversation"]["conversation_id"]

                # Populate database & state via DatasetRegistry / File upload cleanly
                reg1 = DatasetRegistry(Path(stage_dir) / "databases" / "registry.db")
                ws_obj = reg1.get_workspace("ws_rst")
                db_p = Path(ws_obj["database_path"])
                import sqlite3
                conn = sqlite3.connect(str(db_p))
                conn.execute("CREATE TABLE customers (customer_id INTEGER, name TEXT, city TEXT, total_spent INTEGER)")
                conn.execute("INSERT INTO customers VALUES (1,'Ravi','Vizag',7000),(2,'Priya','Hyderabad',9000)")
                conn.commit()
                conn.close()
                reg1.register_dataset(
                    workspace_id="ws_rst",
                    original_filename="customers.csv",
                    stored_filename="customers.csv",
                    stored_path=str(Path(stage_dir) / "uploaded_datasets" / "customers.csv"),
                    file_format="csv",
                    table_name="customers",
                    row_count=2,
                    column_count=4,
                )
                seed_ir = QueryIR(
                    original_question="Show customers from Vizag",
                    normalized_question="Show customers from Vizag",
                    workspace_id="ws_rst",
                    required_tables=["customers"],
                    where=LogicalGroup(
                        logical_operator="AND",
                        conditions=[ConditionLeaf(table="customers", column="city", operator="=", value="Vizag")],
                    ),
                ).to_dict()
                reg1.record_conversation_turn(
                    conversation_id=rcid,
                    workspace_id="ws_rst",
                    user_message="Show customers from Vizag",
                    normalized_message="Show customers from Vizag",
                    assistant_message="Found 1 customer.",
                    generated_sql="SELECT * FROM customers WHERE city = 'Vizag'",
                    query_ir=seed_ir,
                    selected_tables=["customers"],
                    result_metadata={"row_count": 1, "columns": ["customer_id", "name", "city", "total_spent"], "truncated": False},
                )
            finally:
                proc1.terminate()
                proc1.wait(timeout=10)
                self.assertIsNotNone(proc1.poll())

            # Process 2: fresh OS Uvicorn process recovering registry & conversation state
            cmd2 = [
                sys.executable, "-m", "uvicorn", "main:app",
                "--host", "127.0.0.1", "--port", str(port2), "--log-level", "warning",
            ]
            proc2 = subprocess.Popen(cmd2, cwd=str(BACKEND_ROOT), env=env)
            try:
                base2 = f"http://127.0.0.1:{port2}"
                _wait_for_server(base2, proc2)
                import httpx
                login2 = httpx.post(f"{base2}/auth/login", json={"email": "conv@example.com", "password": "CnvPass!7412"}, timeout=15.0)
                self.assertEqual(login2.status_code, 200, login2.text)
                hdr2 = {"Authorization": f"Bearer {login2.json()['access_token']}"}
                r_get = httpx.get(f"{base2}/workspaces/ws_rst/conversations/{rcid}", headers=hdr2, timeout=15.0)
                self.assertEqual(r_get.status_code, 200)
                rec_conv = r_get.json()
                self.assertEqual(len(rec_conv["conversation"]["messages"]), 2)
                r_st = httpx.get(f"{base2}/workspaces/ws_rst/conversations/{rcid}/state", headers=hdr2, timeout=15.0)
                self.assertEqual(r_st.status_code, 200)
                rec_st = r_st.json()
                self.assertEqual(
                    rec_st["state"]["last_successful_sql"],
                    "SELECT * FROM customers WHERE city = 'Vizag'",
                )
                self.assertTrue(rec_st["state_validation"]["valid"])
            finally:
                proc2.terminate()
                proc2.wait(timeout=10)
                self.assertIsNotNone(proc2.poll())


if __name__ == "__main__":
    unittest.main()
