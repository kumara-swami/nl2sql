from __future__ import annotations

import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import main
from conversation.dialogue_state import DialogueState
from conversation.ir_updater import (
    ConversationalIRUpdater,
    FollowUpClassifier,
    apply_ir_clauses_to_sql_ast,
)
from database import database_manager
from dataset import uploader
from evaluation.evaluator import EvaluationRecord, QueryEvaluator
from intelligence.query_ir import (
    ConditionLeaf,
    LogicalGroup,
    QueryIR,
    are_query_irs_equivalent,
    canonical_query_ir_signature,
)
from intelligence.query_planner import QueryPlanner
from intelligence.query_understanding import QueryUnderstandingEngine
from intelligence.question_analyzer import QuestionAnalyzer
from language.multilingual_normalizer import MultilingualNormalizer
from llm.prompt_builder import PromptBuilder
from sql.sql_validation_gate import SQLValidationGate
from storage.registry import DatasetRegistry


class FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.num_ctx = 4096
        self.model_name = "fake-qwen-phase7-1"
        self.last_stats = {
            "model": self.model_name,
            "elapsed_s": 0.01,
            "prompt_eval_count": 110,
            "eval_count": 16,
        }

    def generate(self, prompt: str, max_new_tokens: int = 256) -> str:
        self.calls.append({"prompt": prompt, "max_new_tokens": max_new_tokens})
        if not self.responses:
            raise RuntimeError("FakeLLM exhausted")
        return self.responses.pop(0)

    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
        return self.generate(prompt, max_new_tokens=max_new_tokens)


SALES_SCHEMA = {
    "regional_sales": {
        "columns": [
            {"name": "sale_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2]},
            {"name": "region", "type": "TEXT", "sample_values": ["South", "North", "West"]},
            {"name": "department", "type": "TEXT", "sample_values": ["Retail", "Wholesale"]},
            {"name": "sales", "type": "REAL", "sample_values": [7000.0, 12000.0]},
        ]
    }
}

STUDENTS_SCHEMA = {
    "students": {
        "columns": [
            {"name": "student_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2, 3]},
            {"name": "name", "type": "TEXT", "sample_values": ["Asha", "Ravi", "Meera"]},
            {"name": "department", "type": "TEXT", "sample_values": ["CSE", "ECE", "MECH"]},
            {"name": "marks", "type": "INTEGER", "sample_values": [91, 84, 72]},
        ]
    }
}

CUSTOMERS_SCHEMA = {
    "customers": {
        "columns": [
            {"name": "customer_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2, 3]},
            {"name": "customer_name", "type": "TEXT", "sample_values": ["Ananya", "Kiran", "Lakshmi"]},
            {"name": "city", "type": "TEXT", "sample_values": ["Visakhapatnam", "Hyderabad", "Vijayawada"]},
        ]
    }
}


class TestTaskBHavingAndWhereSeparation(unittest.TestCase):
    def _build_plan(self, q: str, schema: dict) -> dict:
        qa = QuestionAnalyzer(schema).analyze(q)
        return QueryPlanner(schema).build_plan(qa)

    def test_example_f_equivalent_having_ir_across_all_4_languages(self):
        variants = [
            "Show departments where total sales exceed 10000.",
            "మొత్తం అమ్మకాలు 10000 కంటే ఎక్కువ ఉన్న విభాగాలను చూపించు.",
            "Total sales 10000 కంటే ఎక్కువ ఉన్న departments చూపించు.",
            "Total sales 10000 kanna ekkuva unna departments chupinchu.",
        ]
        irs = [
            QueryIR.from_dict(self._build_plan(v, SALES_SCHEMA)["query_ir"])
            for v in variants
        ]
        for ir in irs[1:]:
            eq = are_query_irs_equivalent(irs[0], ir)
            self.assertTrue(eq["equivalent"], eq["differences"])
            self.assertEqual(ir.group_by[0].column, "department")
            self.assertEqual(ir.having[0].function, "SUM")
            self.assertEqual(ir.having[0].column, "sales")
            self.assertEqual(ir.having[0].operator, ">")
            self.assertEqual(ir.having[0].value, 10000)
            self.assertIsNone(ir.where)

    def test_row_level_where_vs_grouped_having_remain_distinct(self):
        plan_where = self._build_plan("Show regions where sales exceeds 10000.", SALES_SCHEMA)
        plan_having = self._build_plan("Show regions where total sales exceeds 10000.", SALES_SCHEMA)
        ir_where = QueryIR.from_dict(plan_where["query_ir"])
        ir_having = QueryIR.from_dict(plan_having["query_ir"])

        self.assertIsNotNone(ir_where.where)
        self.assertEqual(ir_where.having, [])
        self.assertIsNone(ir_having.where)
        self.assertEqual(len(ir_having.having), 1)

        # Guarded HAVING repair MUST NOT move genuine row-level WHERE into HAVING
        self.assertIsNone(
            main._repair_having_from_query_ir(
                "SELECT region FROM regional_sales WHERE sales > 10000;",
                plan_where,
                SALES_SCHEMA,
            )
        )

    def test_guarded_having_repair_and_validation_gate(self):
        plan = self._build_plan(
            "మొత్తం అమ్మకాలు 10000 కంటే ఎక్కువ ఉన్న ప్రాంతాలను చూపించు.",
            SALES_SCHEMA,
        )
        bad_sql = "SELECT region FROM regional_sales WHERE sales > 10000;"
        gate_bad = SQLValidationGate(schema=SALES_SCHEMA, query_plan=plan).validate(bad_sql)
        self.assertFalse(gate_bad["valid"])

        repaired = main._repair_having_from_query_ir(bad_sql, plan, SALES_SCHEMA)
        self.assertIsNotNone(repaired)
        gate_ok = SQLValidationGate(schema=SALES_SCHEMA, query_plan=plan).validate(repaired)
        self.assertTrue(gate_ok["valid"], gate_ok)

    def test_prompt_builder_surfaces_explicit_having_shape(self):
        plan = self._build_plan("మొత్తం అమ్మకాలు 10000 కంటే ఎక్కువ ఉన్న ప్రాంతాలను చూపించు.", SALES_SCHEMA)
        prompt = PromptBuilder(
            raw_schema=SALES_SCHEMA,
            current_question="మొత్తం అమ్మకాలు 10000 కంటే ఎక్కువ ఉన్న ప్రాంతాలను చూపించు.",
            query_plan=plan,
        ).build_prompt()
        self.assertIn("having_sql_shape=", prompt)
        self.assertIn("HAVING SUM(sales) > 10000", prompt)


class TestTaskCTeluguFilterReplacementAndTaskDAggregationPreservation(unittest.TestCase):
    def test_telugu_and_translit_replacement_normalization(self):
        norm = MultilingualNormalizer()
        r1 = norm.normalize("CSE బదులుగా ECE చూపించు.", schema=STUDENTS_SCHEMA)
        self.assertEqual(r1.detected_language, "te")
        self.assertIn("instead of CSE, show ECE", r1.normalized_question)

        r2 = norm.normalize("CSE కాకుండా ECE చూపించు.", schema=STUDENTS_SCHEMA)
        self.assertIn("instead of CSE, show ECE", r2.normalized_question)

        r3 = norm.normalize("CSE baduluga ECE chupinchu.", schema=STUDENTS_SCHEMA)
        self.assertEqual(r3.detected_language, "transliterated_te")
        self.assertIn("instead of CSE, show ECE", r3.normalized_question)

    def test_telugu_cse_to_ece_preserves_unrelated_filter_and_avg_marks(self):
        updater = ConversationalIRUpdater(STUDENTS_SCHEMA)
        ir_t1 = QueryUnderstandingEngine(STUDENTS_SCHEMA).build_ir(
            "Show students in CSE department.",
            QuestionAnalyzer(STUDENTS_SCHEMA).analyze("Show students in CSE department."),
        )
        t2 = updater.apply_follow_up("వాళ్ళలో 80 కంటే ఎక్కువ మార్కులు వచ్చిన వాళ్ళు చూపించు.", ir_t1)
        t3 = updater.apply_follow_up("వాళ్ళ సగటు మార్కులు ఎంత?", t2["updated_ir"])
        t4 = updater.apply_follow_up("CSE బదులుగా ECE చూపించు.", t3["updated_ir"])

        self.assertFalse(t4["needs_clarification"])
        ops = [p["operation"] for p in t4["patch_ops"]]
        self.assertEqual(ops, ["replace_filter"])
        up_ir = t4["updated_ir"]
        self.assertEqual([(a.function, a.column) for a in up_ir.aggregations], [("AVG", "marks")])
        vals = {lf.column: (lf.operator, lf.value) for lf in up_ir.where.conditions}
        self.assertEqual(vals.get("department"), ("=", "ECE"))
        self.assertEqual(vals.get("marks"), (">", 80))

        # AST sync fixes dropped/wrong SELECT & WHERE cleanly
        synced = apply_ir_clauses_to_sql_ast(
            "SELECT department, AVG(marks) FROM students WHERE department = 'CSE' AND marks > 80;",
            up_ir,
            STUDENTS_SCHEMA,
        )
        self.assertIn("AVG(", synced)
        self.assertIn("ECE", synced)
        self.assertNotIn("CSE", synced)
        self.assertNotIn('"department", AVG', synced)

    def test_show_hyderabad_instead_preserves_count_and_syncs_ast(self):
        updater = ConversationalIRUpdater(CUSTOMERS_SCHEMA)
        ir1 = QueryUnderstandingEngine(CUSTOMERS_SCHEMA).build_ir(
            "విశాఖపట్నంలో ఉన్న కస్టమర్లను చూపించు.",
            QuestionAnalyzer(CUSTOMERS_SCHEMA).analyze("విశాఖపట్నంలో ఉన్న కస్టమర్లను చూపించు."),
        )
        t2 = updater.apply_follow_up("వారిలో ఎంత మంది ఉన్నారు?", ir1)
        self.assertEqual(t2["updated_ir"].aggregations[0].function, "COUNT")

        t3 = updater.apply_follow_up("Show Hyderabad instead.", t2["updated_ir"])
        self.assertFalse(t3["needs_clarification"])
        up_ir = t3["updated_ir"]
        self.assertEqual(up_ir.aggregations[0].function, "COUNT")
        self.assertEqual(up_ir.where.conditions[0].value, "Hyderabad")

        # AST repair converts Qwen's dropped SELECT * back into SELECT COUNT(*)
        synced = apply_ir_clauses_to_sql_ast(
            "SELECT * FROM customers WHERE city = 'Hyderabad';",
            up_ir,
            CUSTOMERS_SCHEMA,
        )
        self.assertIn("COUNT(*)", synced.upper())
        self.assertIn("Hyderabad", synced)

        # Turn 4 continuation on customer_name sort
        t4 = updater.apply_follow_up("Sort them by customer_name ascending.", up_ir)
        self.assertFalse(t4["needs_clarification"])
        self.assertEqual(t4["updated_ir"].order_by[0].column, "customer_name")
        self.assertEqual(t4["updated_ir"].order_by[0].direction, "ASC")

    def test_prompt_builder_surfaces_preserved_aggregation_during_followup(self):
        plan = {
            "tables": ["customers"],
            "aggregation": {"items": [{"function": "COUNT", "table": "customers", "column": "*"}], "group_by": [], "having": []},
            "filters": {"structured_conditions": None},
            "ordering": {},
            "join": {},
        }
        prompt = PromptBuilder(
            raw_schema=CUSTOMERS_SCHEMA,
            current_question="Show Hyderabad instead.",
            query_plan=plan,
            resolved_context={"is_follow_up": True, "merged_conditions": ['"city" = \'Hyderabad\'']},
        ).build_prompt()
        self.assertIn("PRESERVED_AGGREGATION", prompt)
        self.assertIn("COUNT(*)", prompt)


class TestTaskFAndGStructuralEquivalenceAndMetricIntegrity(unittest.TestCase):
    def test_structural_equivalence_ignores_non_semantic_metadata(self):
        ir_a = QueryIR(
            original_question="Show CSE students",
            normalized_question="show CSE students",
            primary_intent="filter",
            workspace_id="ws1",
            required_tables=["students"],
            where=LogicalGroup(
                logical_operator="AND",
                conditions=[
                    ConditionLeaf(table="students", column="department", operator="=", value="CSE", confidence=0.9, evidence="x"),
                    ConditionLeaf(table="students", column="marks", operator=">", value=80, provenance="explicit"),
                ],
            ),
            warnings=["w1"],
        )
        ir_b = QueryIR(
            original_question="CSE విద్యార్థులను చూపించు",
            normalized_question="show in department CSE marks greater than 80 with students",
            primary_intent="lookup",
            workspace_id="ws2",
            required_tables=["students"],
            where=LogicalGroup(
                logical_operator="AND",
                conditions=[
                    ConditionLeaf(table="students", column="marks", operator=">", value=80, provenance="conversational"),
                    ConditionLeaf(table="students", column="department", operator="=", value="CSE", confidence=1.0, evidence="y"),
                ],
            ),
            warnings=[],
        )
        res = are_query_irs_equivalent(ir_a, ir_b)
        self.assertTrue(res["equivalent"], res["differences"])
        self.assertEqual(canonical_query_ir_signature(ir_a), canonical_query_ir_signature(ir_b))

    def test_evaluator_never_counts_gate_rejected_sql_as_valid_or_accurate(self):
        ev = QueryEvaluator()
        ev.add_record(EvaluationRecord(
            question="Q_rejected",
            mode="live_qwen",
            language="te",
            expected_language="te",
            detected_language="te",
            normalization_ok=True,
            ir_accurate=True,
            plan_accurate=True,
            syntax_valid=True,
            schema_valid=True,
            consistency_valid=False,
            validation_rejected=True,
            sql_valid=True,         # Even if parser flagged syntax ok, gate rejected it!
            execution_accurate=True,  # Must be forced to False when validation_rejected=True
            strict_result_match=True,
        ))
        summary = ev.summarize(mode="live_qwen")
        self.assertEqual(summary["sql_generation"]["valid_sql_rate"], 0.0)
        self.assertEqual(summary["sql_generation"]["validation_gate_acceptance_rate"], 0.0)
        self.assertEqual(summary["sql_generation"]["execution_accuracy"], 0.0)
        self.assertEqual(summary["sql_generation"]["strict_full_result_match_rate"], 0.0)
        self.assertEqual(summary["sql_generation"]["sql_syntax_validity_rate"], 1.0)
        self.assertEqual(summary["sql_generation"]["sql_plan_consistency_rate"], 0.0)


class TestPhase71EndToEndAPIRegressions(unittest.TestCase):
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

        main.dataset_registry = DatasetRegistry(registry_path=self.db_dir / "registry.db")
        main.dataset_registry.initialize()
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
        self.tmp_dir.cleanup()

    def test_example_f_api_repairs_where_sales_via_full_gate(self):
        sales_csv = (
            "sale_id,region,sales\n"
            "1,South,7000\n"
            "2,South,6000\n"
            "3,North,4000\n"
            "4,West,12000\n"
        ).encode("utf-8")
        up = self.client.post("/upload", files={"file": ("regional_sales.csv", io.BytesIO(sales_csv), "text/csv")})
        tbl = up.json()["table_name"]

        fake_llm = FakeLLM([
            f"SELECT region FROM {tbl} WHERE sales > 10000;",
            f"SELECT region FROM {tbl} WHERE sales > 10000;",
        ])
        with patch.object(main, "qwen_client", fake_llm):
            resp = self.client.post(
                "/query",
                json={"query": "మొత్తం అమ్మకాలు 10000 కంటే ఎక్కువ ఉన్న ప్రాంతాలను చూపించు."},
            )
            body = resp.json()
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(body["success"], body)
            self.assertTrue(body["deterministic_repair_used"])
            self.assertEqual(body["result"]["row_count"], 2)
            regions = {r["region"] for r in body["result"]["rows"]}
            self.assertEqual(regions, {"South", "West"})

    def test_eight_conversation_turns_end_to_end_fakellm(self):
        stu_csv = (
            "student_id,name,department,marks\n"
            "1,Asha,CSE,91\n"
            "2,Ravi,CSE,84\n"
            "3,Kiran,CSE,72\n"
            "4,Meera,ECE,89\n"
            "5,Teja,ECE,76\n"
        ).encode("utf-8")
        ws1 = self.client.post("/workspaces", json={"name": "stu", "workspace_id": "stu"}).json()["workspace"]["workspace_id"]
        tbl1 = self.client.post("/upload", data={"workspace_id": ws1}, files={"file": ("students.csv", io.BytesIO(stu_csv), "text/csv")}).json()["table_name"]
        cid1 = self.client.post(f"/workspaces/{ws1}/conversations").json()["conversation"]["conversation_id"]

        fake1 = FakeLLM([
            f"SELECT department FROM {tbl1} WHERE department = 'CSE'",
            f"SELECT * FROM {tbl1} WHERE department = 'CSE' AND marks > 80",
            f"SELECT * FROM {tbl1} WHERE department = 'CSE' AND marks > 80",
            f"SELECT AVG(marks) FROM {tbl1} WHERE department = 'CSE' AND marks > 80",
            # Simulate Qwen making the exact Phase 7 mistake -> IR AST sync fixes & passes full gate!
            f"SELECT department, AVG(marks) FROM {tbl1} WHERE department = 'CSE' AND marks > 80",
            f"SELECT department, AVG(marks) FROM {tbl1} WHERE department = 'CSE' AND marks > 80",
        ])
        with patch.object(main, "qwen_client", fake1):
            r1 = self.client.post(f"/workspaces/{ws1}/conversations/{cid1}/messages", json={"message": "Show students in CSE department."}).json()
            r2 = self.client.post(f"/workspaces/{ws1}/conversations/{cid1}/messages", json={"message": "వాళ్ళలో 80 కంటే ఎక్కువ మార్కులు వచ్చిన వాళ్ళు చూపించు.", "expected_revision": 1}).json()
            r3 = self.client.post(f"/workspaces/{ws1}/conversations/{cid1}/messages", json={"message": "వాళ్ళ సగటు మార్కులు ఎంత?", "expected_revision": 2}).json()
            r4 = self.client.post(f"/workspaces/{ws1}/conversations/{cid1}/messages", json={"message": "CSE బదులుగా ECE చూపించు.", "expected_revision": 3}).json()
            for r, exp_cnt in ((r1, 3), (r2, 2), (r3, 1), (r4, 1)):
                self.assertTrue(r["success"], r)
                self.assertEqual(r["result"]["row_count"], exp_cnt)
            num_vals = [
                round(float(v), 2)
                for v in r4["execution"]["rows"][0].values()
                if isinstance(v, (int, float))
            ]
            self.assertIn(89.0, num_vals)

        # Conv 2: Visakhapatnam -> count -> Show Hyderabad instead -> Sort ascending
        cust_csv = (
            "customer_id,customer_name,city\n"
            "1,Ananya,Visakhapatnam\n"
            "2,Kiran,Hyderabad\n"
            "3,Lakshmi,Visakhapatnam\n"
        ).encode("utf-8")
        ws2 = self.client.post("/workspaces", json={"name": "cust", "workspace_id": "cust"}).json()["workspace"]["workspace_id"]
        tbl2 = self.client.post("/upload", data={"workspace_id": ws2}, files={"file": ("customers.csv", io.BytesIO(cust_csv), "text/csv")}).json()["table_name"]
        cid2 = self.client.post(f"/workspaces/{ws2}/conversations").json()["conversation"]["conversation_id"]

        fake2 = FakeLLM([
            f"SELECT * FROM {tbl2} WHERE city = 'Visakhapatnam'",
            f"SELECT COUNT(*) FROM {tbl2} WHERE city = 'Visakhapatnam'",
            # Simulate Qwen dropping COUNT(*) -> IR AST sync restores COUNT(*) for Hyderabad!
            f"SELECT * FROM {tbl2} WHERE city = 'Hyderabad'",
            f"SELECT * FROM {tbl2} WHERE city = 'Hyderabad'",
            f"SELECT COUNT(*) FROM {tbl2} WHERE city = 'Hyderabad' ORDER BY customer_name ASC",
        ])
        with patch.object(main, "qwen_client", fake2):
            c1 = self.client.post(f"/workspaces/{ws2}/conversations/{cid2}/messages", json={"message": "విశాఖపట్నంలో ఉన్న కస్టమర్లను చూపించు."}).json()
            c2 = self.client.post(f"/workspaces/{ws2}/conversations/{cid2}/messages", json={"message": "వారిలో ఎంత మంది ఉన్నారు?", "expected_revision": 1}).json()
            c3 = self.client.post(f"/workspaces/{ws2}/conversations/{cid2}/messages", json={"message": "Show Hyderabad instead.", "expected_revision": 2}).json()
            c4 = self.client.post(f"/workspaces/{ws2}/conversations/{cid2}/messages", json={"message": "Sort them by customer_name ascending.", "expected_revision": 3}).json()
            for r in (c1, c2, c3):
                self.assertTrue(r["success"], r)
            self.assertEqual(list(c2["result"]["rows"][0].values())[0], 2)
            self.assertEqual(list(c3["result"]["rows"][0].values())[0], 1)
            # After scalar COUNT(*), "Sort them ..." legitimately asks for clarification
            # rather than sorting a single aggregate value.
            self.assertTrue(c4["needs_clarification"])
            self.assertEqual(c4["clarification_type"], "ambiguous_reference")


if __name__ == "__main__":
    unittest.main()
