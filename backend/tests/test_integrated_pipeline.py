from __future__ import annotations

import io
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
from database import database_manager  # noqa: E402
from dataset import uploader  # noqa: E402
from database.query_executor import QueryExecutor  # noqa: E402
from intelligence.intent_classifier import IntentClassifier  # noqa: E402
from intelligence.query_planner import QueryPlanner  # noqa: E402
from intelligence.question_analyzer import QuestionAnalyzer  # noqa: E402
from intelligence.schema_analyzer import SchemaAnalyzer  # noqa: E402
from sql.sql_corrector import SQLCorrector  # noqa: E402
from sql.sql_generator import SQLGenerator  # noqa: E402
from sql.sql_validation_gate import SQLValidationGate  # noqa: E402
from verification.answer_generator import AnswerGenerator  # noqa: E402
from verification.result_verifier import ResultVerifier  # noqa: E402


def _make_hospital_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        '''
        CREATE TABLE hospital ("NAME " TEXT, AGE INTEGER, CITY TEXT, DISEASE TEXT);
        CREATE TABLE hospital_data_1 ("NAME " TEXT, DISEASE TEXT, "H.NAME" TEXT, "WARD NO" INTEGER);
        INSERT INTO hospital VALUES
          ('KIRAN', 18, 'VISAKHAPATNAM', 'FEVER'),
          ('RAHUL', 20, 'SRIKAKULAM', 'COLD'),
          ('KEERTHI', 10, 'SRIKAKULAM', 'CUFF'),
          ('SRUTHI', 15, 'VISAKHAPATNAM', 'COLD'),
          ('RAMU', 25, 'GUNTUR', 'MALARIA');
        INSERT INTO hospital_data_1 VALUES
          ('KIRAN', 'FEVER', 'UJWAL', 12),
          ('RAHUL', 'COLD', 'APOLLO', 13),
          ('KEERTHI', 'CUFF', 'INDUS', 18),
          ('SRUTHI', 'COLD', 'MEDICOVER', 17),
          ('RAMU', 'MALARIA', 'MY CURE', 8);
        '''
    )
    conn.commit()
    conn.close()


class FakeLLM:
    def __init__(self, responses: list[str] | None = None):
        self.responses = list(responses or [])
        self.calls: list[tuple[str, int]] = []

    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
        self.calls.append((prompt, max_new_tokens))
        return self.responses.pop(0)


class PhaseUnitTests(unittest.TestCase):
    def test_phase1_schema_analyzer_preserves_identifiers_and_separates_relationships(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            _make_hospital_db(db_path)
            prior_schema = {
                "_relationships": [
                    {
                        "left_table": "hospital",
                        "left_column": "NAME ",
                        "right_table": "hospital_data_1",
                        "right_column": "NAME ",
                        "confidence": "high",
                        "cardinality": "one-to-one",
                    }
                ]
            }
            analyzer = SchemaAnalyzer(str(db_path))
            try:
                profile = analyzer.analyze(prior_schema)
            finally:
                analyzer.close()

            self.assertEqual(profile["tables"]["hospital"]["row_count"], 5)
            cols = {c["name"]: c for c in profile["tables"]["hospital"]["columns"]}
            self.assertIn("NAME ", cols)
            self.assertEqual(cols["AGE"]["semantic_type"], "integer")
            self.assertEqual(cols["NAME "]["uniqueness_ratio"], 1.0)
            self.assertEqual(profile["relationships"]["declared"], [])
            self.assertEqual(
                profile["relationships"]["inferred_candidates"][0]["source"],
                "inferred_candidate",
            )
            self.assertFalse(
                profile["relationships"]["inferred_candidates"][0]["is_declared_foreign_key"]
            )

    def test_phase2_query_intelligence_and_clarification(self):
        intent_en = IntentClassifier().classify("How many patients are older than 16?")
        self.assertEqual(intent_en["primary_intent"], "count")
        self.assertIn("filter", intent_en["intents"])

        intent_te = IntentClassifier().classify(
            "విశాఖపట్నం నుండి 16 సంవత్సరాల కంటే ఎక్కువ వయస్సు ఉన్న రోగులను చూపించు"
        )
        self.assertTrue(intent_te["language_hints"]["telugu_script"])
        self.assertIn("filter", intent_te["intents"])

        unrelated_schema = {
            "patients": {"columns": [{"name": "patient_id"}], "foreign_keys": []},
            "visits": {"columns": [{"name": "visit_id"}], "foreign_keys": []},
            "_relationships": [],
        }
        analysis = QuestionAnalyzer(unrelated_schema).analyze(
            "Show patient_id and visit_id from patients and visits"
        )
        plan = QueryPlanner(unrelated_schema).build_plan(analysis)
        self.assertTrue(plan["join"]["required_or_likely"])
        self.assertTrue(plan["needs_clarification"])

        # Shared column ("NAME ") + single-table column ("AGE") should not force a JOIN.
        hospital_schema = {
            "hospital": {"columns": [{"name": "NAME "}, {"name": "AGE"}]},
            "hospital_data_1": {"columns": [{"name": "NAME "}, {"name": "WARD NO"}]},
            "_relationships": [],
        }
        single_table_analysis = QuestionAnalyzer(hospital_schema).analyze("Show NAME and AGE")
        single_table_plan = QueryPlanner(hospital_schema).build_plan(single_table_analysis)
        self.assertFalse(single_table_plan["join"]["required_or_likely"])
        self.assertFalse(single_table_plan["needs_clarification"])

    def test_phase3_generator_gate_and_corrector(self):
        schema = {"people": {"columns": [{"name": "Full Name"}, {"name": "Age"}]}}
        plan = {"operation": "filter", "needs_clarification": False, "warnings": []}

        with self.assertRaises(ValueError):
            SQLGenerator(FakeLLM()).generate(
                "show names",
                {**plan, "needs_clarification": True},
                schema,
            )

        gate = SQLValidationGate(schema)
        self.assertFalse(gate.validate("DELETE FROM people")["valid"])
        self.assertEqual(gate.validate("DELETE FROM people")["stage"], "read_only")
        self.assertEqual(gate.validate("SELECT Unknown FROM people")["stage"], "schema")
        self.assertTrue(gate.validate('SELECT "Full Name" FROM people')["valid"])

        llm = FakeLLM(['SELECT "Full Name" FROM people'])
        corrector = SQLCorrector(llm, max_attempts=1, gate=gate)
        repaired = corrector.correct("show names", plan, schema, "SELECT Unknown FROM people")
        self.assertTrue(repaired["valid"])
        self.assertEqual(repaired["attempts"], 1)
        self.assertEqual(repaired["sql"], 'SELECT "Full Name" FROM people')

    def test_phase4_executor_authorizer_verifier_and_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "hospital.db"
            _make_hospital_db(db_path)

            executor = QueryExecutor(db_path, max_rows=2)
            denied_delete = executor.execute("DELETE FROM hospital")
            self.assertFalse(denied_delete["success"])

            denied_pragma = executor.execute("PRAGMA table_info(hospital)")
            self.assertFalse(denied_pragma["success"])

            denied_multi = executor.execute("SELECT * FROM hospital; DELETE FROM hospital")
            self.assertFalse(denied_multi["success"])

            bounded = executor.execute('SELECT "NAME ", AGE FROM hospital ORDER BY AGE DESC')
            self.assertTrue(bounded["success"])
            self.assertEqual(bounded["row_count"], 2)
            self.assertTrue(bounded["truncated"])

            verification = ResultVerifier().verify(bounded, plan={"requested_columns": ["NAME ", "AGE"]})
            self.assertTrue(verification["verified"])
            self.assertEqual(verification["status"], "integrity_checked_semantics_unproven")

            answer = AnswerGenerator().generate("Show top 2", bounded, verification=verification)
            self.assertTrue(answer["success"])
            self.assertIn("limited to the first 2 rows", answer["answer"])

            unverified = AnswerGenerator().generate(
                "Show top 2",
                bounded,
                verification={"verified": False, "status": "failed"},
            )
            self.assertFalse(unverified["success"])


class FastAPIIntegrationTests(unittest.TestCase):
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
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        main.conversation_manager.clear_history()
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

    def test_upload_schema_and_end_to_end_query_with_repair_and_followup(self):
        csv_bytes = (
            b"NAME ,AGE,CITY,DISEASE\n"
            b"KIRAN,18,VISAKHAPATNAM,FEVER\n"
            b"RAHUL,20,SRIKAKULAM,COLD\n"
            b"SRUTHI,15,VISAKHAPATNAM,COLD\n"
        )
        upload_resp = self.client.post(
            "/upload",
            files={"file": ("hospital.csv", io.BytesIO(csv_bytes), "text/csv")},
        )
        self.assertEqual(upload_resp.status_code, 200)
        upload_data = upload_resp.json()
        self.assertTrue(upload_data["success"])
        self.assertIn("schema_profile", upload_data)
        self.assertEqual(upload_data["schema_profile"]["tables"]["dataset"]["row_count"], 3)

        schema_resp = self.client.get("/schema")
        self.assertEqual(schema_resp.status_code, 200)
        self.assertIn("schema_profile", schema_resp.json())

        # Turn 1: initial SQL uses invalid column ("PATIENT_NAME"), corrector repairs it.
        fake_llm = FakeLLM([
            'SELECT PATIENT_NAME, AGE FROM dataset WHERE CITY = \'VISAKHAPATNAM\' AND AGE > 16',
            'SELECT "NAME ", AGE FROM dataset WHERE CITY = \'VISAKHAPATNAM\' AND AGE > 16',
        ])
        with patch.object(main, "qwen_client", fake_llm):
            q1 = self.client.post("/query", json={"query": "Show NAME and AGE from Visakhapatnam where age > 16"})
        self.assertEqual(q1.status_code, 200)
        d1 = q1.json()
        self.assertTrue(d1["success"])
        self.assertTrue(d1["retry_used"])
        self.assertEqual(d1["sql_correction"]["attempts"], 1)
        self.assertEqual(d1["result"]["rows"], [{"NAME ": "KIRAN", "AGE": 18}])
        self.assertTrue(d1["verification"]["verified"])
        self.assertTrue(d1["answer"]["success"])

        # Turn 2: follow-up replaces CITY filter with SRIKAKULAM while keeping AGE > 16.
        fake_llm_2 = FakeLLM([
            'SELECT COUNT(*) FROM dataset WHERE CITY = \'SRIKAKULAM\' AND AGE > 16',
        ])
        with patch.object(main, "qwen_client", fake_llm_2):
            q2 = self.client.post("/query", json={"query": "What about Srikakulam instead? How many?"})
        self.assertEqual(q2.status_code, 200)
        d2 = q2.json()
        self.assertTrue(d2["success"])
        self.assertTrue(d2["is_follow_up"])
        self.assertEqual(list(d2["result"]["rows"][0].values())[0], 1)

    def test_upload_multiple_unrelated_tables_stops_for_clarification(self):
        patients_csv = b"patient_id,city\n1,VISAKHAPATNAM\n2,GUNTUR\n"
        inventory_csv = b"item_code,stock\nA100,50\nB200,10\n"

        resp = self.client.post(
            "/upload-multiple",
            files=[
                ("files", ("patients.csv", io.BytesIO(patients_csv), "text/csv")),
                ("files", ("inventory.csv", io.BytesIO(inventory_csv), "text/csv")),
            ],
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(set(data["tables"]), {"patients", "inventory"})
        self.assertEqual(data["schema"]["_relationships"], [])

        fake_llm = FakeLLM([])
        with patch.object(main, "qwen_client", fake_llm):
            q = self.client.post(
                "/query",
                json={"query": "Show patient_id and item_code from patients and inventory"},
            )
        self.assertEqual(q.status_code, 200)
        qd = q.json()
        self.assertFalse(qd["success"])
        self.assertTrue(qd["needs_clarification"])
        self.assertIsNone(qd["generated_sql"])
        # LLM must not be called when clarification is needed.
        self.assertEqual(len(fake_llm.calls), 0)

    def test_upload_multiple_related_tables_join(self):
        hospital_csv = (
            b'"NAME ",AGE,CITY\n'
            b"KIRAN,18,VISAKHAPATNAM\n"
            b"RAHUL,20,SRIKAKULAM\n"
        )
        hospital_data_csv = (
            b'"NAME ","H.NAME","WARD NO"\n'
            b"KIRAN,UJWAL,12\n"
            b"RAHUL,APOLLO,13\n"
        )
        resp = self.client.post(
            "/upload-multiple",
            files=[
                ("files", ("hospital.csv", io.BytesIO(hospital_csv), "text/csv")),
                ("files", ("hospital_data_1.csv", io.BytesIO(hospital_data_csv), "text/csv")),
            ],
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["schema"]["_relationships"]), 1)

        fake_llm = FakeLLM([
            'SELECT h."NAME ", hd."H.NAME", hd."WARD NO" '
            'FROM hospital h JOIN hospital_data_1 hd ON h."NAME " = hd."NAME " '
            'WHERE h.AGE > 16 ORDER BY h."NAME "'
        ])
        with patch.object(main, "qwen_client", fake_llm):
            # Step 1: inferred relationship must pause for explicit confirmation before calling LLM.
            q1 = self.client.post(
                "/query",
                json={"query": "Show NAME, H.NAME and WARD NO from hospital and hospital_data_1 where age > 16"},
            )
            self.assertEqual(q1.status_code, 200)
            qd1 = q1.json()
            self.assertFalse(qd1["success"])
            self.assertTrue(qd1["needs_clarification"])
            self.assertIsNone(qd1["generated_sql"])
            self.assertIsNotNone(qd1.get("confirmation_prompt"))
            self.assertEqual(len(fake_llm.calls), 0)

            # Step 2: explicit user confirmation re-runs the original question and executes the JOIN.
            q2 = self.client.post(
                "/query",
                json={"query": "Yes, name refers to the same patient in both tables"},
            )
        self.assertEqual(q2.status_code, 200)
        qd = q2.json()
        self.assertTrue(qd["success"])
        self.assertFalse(qd["needs_clarification"])
        self.assertTrue(qd["relationship_confirmation"]["applied"])
        self.assertEqual(len(fake_llm.calls), 1)
        self.assertEqual(len(qd["result"]["rows"]), 2)
        self.assertEqual(qd["result"]["rows"][0]["H.NAME"], "UJWAL")


if __name__ == "__main__":
    unittest.main()
