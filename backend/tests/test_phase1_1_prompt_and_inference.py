from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
from database import database_manager  # noqa: E402
from dataset import uploader  # noqa: E402
from llm.prompt_builder import PromptBudgetExceededError, PromptBuilder  # noqa: E402
from llm.qwen_client import (  # noqa: E402
    OllamaConnectionError,
    OllamaInferenceError,
    OllamaModelNotFoundError,
    OllamaTimeoutError,
    QwenClient,
)
from sql.sql_validation_gate import SQLValidationGate  # noqa: E402


class PromptBuilderTests(unittest.TestCase):
    def test_1_small_single_table_schema(self):
        schema = {
            "students": {
                "columns": [
                    {"name": "student_id", "type": "INTEGER", "primary_key": True, "sample_values": ["1", "2"]},
                    {"name": "name", "type": "TEXT", "sample_values": ["Ravi", "Priya"]},
                    {"name": "department", "type": "TEXT", "sample_values": ["CSE", "ECE"]},
                ],
                "foreign_keys": [],
            },
            "_relationships": [],
        }
        pb = PromptBuilder(
            raw_schema=schema,
            current_question="Show all students from CSE",
            semantic_hints=[{"type": "categorical_value", "table": "students", "column": "department", "operator": "=", "value": "CSE"}],
            query_plan={"operation": "filter", "tables": ["students"]},
        )
        prompt = pb.build_prompt()
        self.assertIn("TABLE: students", prompt)
        self.assertIn("department (TEXT) | samples: CSE, ECE", prompt)
        self.assertIn("RULES:", prompt)
        self.assertLess(pb.last_prompt_stats["estimated_tokens"], 900)

    def test_2_large_single_table_schema(self):
        cols = [
            {"name": f"metric_{i}", "type": "REAL", "sample_values": [str(i), str(i + 1)]}
            for i in range(40)
        ]
        cols.insert(0, {"name": "department", "type": "TEXT", "sample_values": ["CSE", "ECE"]})
        cols.insert(1, {"name": "marks", "type": "INTEGER", "sample_values": ["85", "91"]})
        schema = {"students": {"columns": cols, "foreign_keys": []}, "_relationships": []}
        pb = PromptBuilder(
            raw_schema=schema,
            current_question="What is the average marks in CSE?",
            semantic_hints=[{"type": "categorical_value", "table": "students", "column": "department", "operator": "=", "value": "CSE"}],
            query_plan={"operation": "average", "tables": ["students"], "aggregation": {"type": "average"}},
        )
        prompt = pb.build_prompt()
        self.assertIn("marks (INTEGER)", prompt)
        self.assertIn("department (TEXT)", prompt)
        self.assertLessEqual(pb.last_prompt_stats["estimated_tokens"], pb.max_prompt_tokens)

    def test_3_multiple_relevant_tables_preserved(self):
        schema = {
            "patients": {
                "columns": [
                    {"name": "patient_id", "type": "INTEGER", "primary_key": True, "sample_values": ["1", "2"]},
                    {"name": "name", "type": "TEXT", "sample_values": ["Kiran"]},
                ],
                "foreign_keys": [],
            },
            "visits": {
                "columns": [
                    {"name": "visit_id", "type": "INTEGER", "primary_key": True, "sample_values": ["10"]},
                    {"name": "patient_id", "type": "INTEGER", "sample_values": ["1"]},
                    {"name": "ward", "type": "INTEGER", "sample_values": ["12"]},
                ],
                "foreign_keys": [{"column": ["patient_id"], "references_table": "patients", "references_column": ["patient_id"]}],
            },
            "_relationships": [],
        }
        plan = {
            "operation": "lookup",
            "tables": ["patients", "visits"],
            "join": {
                "required_or_likely": True,
                "verified_relationships": [
                    {"left_table": "visits", "left_column": "patient_id", "right_table": "patients", "right_column": "patient_id"}
                ],
            },
        }
        pb = PromptBuilder(raw_schema=schema, current_question="Show patient name and ward", query_plan=plan)
        prompt = pb.build_prompt()
        self.assertIn("TABLE: patients", prompt)
        self.assertIn("TABLE: visits", prompt)
        self.assertIn("FK: visits.patient_id -> patients.patient_id", prompt)

    def test_4_many_irrelevant_tables_deprioritized(self):
        schema = {
            "students": {
                "columns": [
                    {"name": "student_id", "type": "INTEGER", "primary_key": True, "sample_values": ["1"]},
                    {"name": "department", "type": "TEXT", "sample_values": ["CSE"]},
                ],
                "foreign_keys": [],
            },
            "_relationships": [],
        }
        for i in range(18):
            schema[f"unrelated_archive_{i}"] = {
                "columns": [{"name": f"col_{j}", "type": "TEXT", "sample_values": ["a", "b", "c", "d"]} for j in range(15)],
                "foreign_keys": [],
            }
        pb = PromptBuilder(
            raw_schema=schema,
            current_question="Show students from CSE",
            semantic_hints=[{"type": "categorical_value", "table": "students", "column": "department", "operator": "=", "value": "CSE"}],
            max_prompt_tokens=900,
        )
        prompt = pb.build_prompt()
        self.assertIn("TABLE: students", prompt)
        self.assertIn("unrelated table(s) omitted", prompt)
        self.assertLessEqual(pb.last_prompt_stats["estimated_tokens"], 900)

    def test_5_relevant_foreign_keys_preserved(self):
        schema = {
            "orders": {
                "columns": [{"name": "order_id", "type": "INTEGER", "primary_key": True}, {"name": "customer_id", "type": "INTEGER"}],
                "foreign_keys": [{"column": ["customer_id"], "references_table": "customers", "references_column": ["id"]}],
            },
            "customers": {
                "columns": [{"name": "id", "type": "INTEGER", "primary_key": True}, {"name": "city", "type": "TEXT", "sample_values": ["Guntur"]}],
                "foreign_keys": [],
            },
            "_relationships": [],
        }
        pb = PromptBuilder(
            raw_schema=schema,
            current_question="Count orders for customers in Guntur",
            semantic_hints=[{"type": "categorical_value", "table": "customers", "column": "city", "operator": "=", "value": "Guntur"}],
        )
        prompt = pb.build_prompt()
        self.assertIn("FK: orders.customer_id -> customers.id", prompt)

    def test_6_long_conversation_history_bounded(self):
        history = [
            {
                "turn": i,
                "original_query": f"Question {i} " + ("x" * 150),
                "generated_sql": f"SELECT * FROM students WHERE id = {i};",
            }
            for i in range(1, 16)
        ]
        pb = PromptBuilder(
            raw_schema={"students": {"columns": [{"name": "id", "type": "INTEGER"}], "foreign_keys": []}},
            conversation_history=history,
            current_question="How many of them passed?",
            resolved_context={"is_follow_up": True, "merged_conditions": ['"id" = 15']},
        )
        prompt = pb.build_prompt()
        self.assertNotIn("Turn 1:", prompt)
        self.assertIn("Turn 15:", prompt)

    def test_7_large_sample_value_collections_capped(self):
        schema = {
            "students": {
                "columns": [
                    {"name": "student_id", "type": "INTEGER", "sample_values": [str(i) for i in range(100)]},
                    {"name": "city", "type": "TEXT", "sample_values": [f"CITY_{i}" for i in range(50)]},
                ],
                "foreign_keys": [],
            }
        }
        pb = PromptBuilder(
            raw_schema=schema,
            current_question="Show students in CITY_1",
            semantic_hints=[{"type": "categorical_value", "table": "students", "column": "city", "operator": "=", "value": "CITY_1"}],
        )
        prompt = pb.build_prompt()
        self.assertNotIn("CITY_40", prompt)
        self.assertNotIn(", 99", prompt)

    def test_8_empty_schema_handled_safely(self):
        pb_str = PromptBuilder(schema="", current_question="Show all rows")
        self.assertIn("No tables are currently available", pb_str.build_prompt())

        pb_dict = PromptBuilder(raw_schema={}, current_question="Show all rows")
        self.assertIn("No tables are currently available", pb_dict.build_prompt())

    def test_9_oversized_required_schema_raises_budget_error(self):
        huge_cols = [{"name": f"required_very_long_column_name_{i}_" + ("z" * 40), "type": "TEXT"} for i in range(120)]
        schema = {"huge_table": {"columns": huge_cols, "foreign_keys": []}}
        pb = PromptBuilder(
            raw_schema=schema,
            current_question="Show all columns from huge_table",
            max_prompt_tokens=600,
        )
        with self.assertRaises(PromptBudgetExceededError) as ctx:
            pb.build_prompt()
        self.assertGreater(ctx.exception.estimated_tokens, 600)

    def test_10_prompt_budget_enforcement(self):
        schema = {
            "students": {
                "columns": [
                    {"name": "student_id", "type": "INTEGER"},
                    {"name": "name", "type": "TEXT", "sample_values": ["Ravi", "Priya", "Arjun"]},
                    {"name": "department", "type": "TEXT", "sample_values": ["CSE", "ECE", "IT"]},
                ],
                "foreign_keys": [],
            }
        }
        pb = PromptBuilder(raw_schema=schema, current_question="List students", max_prompt_tokens=900)
        prompt = pb.build_prompt()
        self.assertLessEqual(PromptBuilder.estimate_tokens(prompt), 900)
        self.assertLessEqual(pb.last_prompt_stats["estimated_tokens"], 900)


class MockedQwenClientTests(unittest.TestCase):
    """Mocked unit tests for QwenClient (no live Ollama calls)."""

    def setUp(self):
        self.client = QwenClient(timeout=15)

    def test_1_successful_ollama_response(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {
            "response": "SELECT * FROM students WHERE department = 'CSE';",
            "prompt_eval_count": 420,
            "eval_count": 14,
            "load_duration": 1_500_000_000,
            "prompt_eval_duration": 8_000_000_000,
            "eval_duration": 1_200_000_000,
            "total_duration": 10_700_000_000,
            "done": True,
            "done_reason": "stop",
        }
        with patch("llm.qwen_client.requests.post", return_value=mock_resp):
            sql = self.client.generate_sql("prompt text", max_new_tokens=128)
        self.assertEqual(sql, "SELECT * FROM students WHERE department = 'CSE';")

    def test_2_empty_response_raises_inference_error(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"response": "   ", "done": True}
        with patch("llm.qwen_client.requests.post", return_value=mock_resp):
            with self.assertRaises(OllamaInferenceError):
                self.client.generate_sql("prompt text")

    def test_3_invalid_json_response_raises_inference_error(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.side_effect = ValueError("bad json")
        with patch("llm.qwen_client.requests.post", return_value=mock_resp):
            with self.assertRaises(OllamaInferenceError):
                self.client.generate_sql("prompt text")

    def test_4_clarification_marker_preserved(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {
            "response": "NEEDS_CLARIFICATION: cannot choose which column to SELECT.",
            "done": True,
        }
        with patch("llm.qwen_client.requests.post", return_value=mock_resp):
            out = self.client.generate_sql("prompt text")
        self.assertEqual(out, "NEEDS_CLARIFICATION")

    def test_5_markdown_sql_output_cleaned(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {
            "response": "Here is the query:\n```sql\nSELECT name FROM students;\n```\nDone.",
            "done": True,
        }
        with patch("llm.qwen_client.requests.post", return_value=mock_resp):
            out = self.client.generate_sql("prompt text")
        self.assertEqual(out, "SELECT name FROM students;")

    def test_6_multi_statement_sql_preserved_for_gate_rejection(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {
            "response": "SELECT * FROM students; DROP TABLE students;",
            "done": True,
        }
        with patch("llm.qwen_client.requests.post", return_value=mock_resp):
            out = self.client.generate_sql("prompt text")
        gate = SQLValidationGate({"students": {"columns": [{"name": "name"}]}})
        self.assertFalse(gate.validate(out)["valid"])

    def test_7_model_unavailable_responses(self):
        with patch("llm.qwen_client.requests.post", side_effect=requests.ConnectionError("refused")):
            with self.assertRaises(OllamaConnectionError):
                self.client.generate_sql("prompt text")

        not_found = MagicMock(status_code=404, reason="Not Found", text='{"error":"model not found"}')
        not_found.json.return_value = {"error": "model 'qwen2.5:1.5b' not found"}
        with patch("llm.qwen_client.requests.post", return_value=not_found):
            with self.assertRaises(OllamaModelNotFoundError):
                self.client.generate_sql("prompt text")

    def test_8_request_timeout_raises_timeout_error(self):
        with patch("llm.qwen_client.requests.post", side_effect=requests.Timeout("read timed out")):
            with self.assertRaises(OllamaTimeoutError):
                self.client.generate_sql("prompt text")

    def test_9_ollama_http_500_raises_inference_error(self):
        err_resp = MagicMock(status_code=500, reason="Internal Server Error", text='{"error":"llama runner failed"}')
        err_resp.json.return_value = {"error": "llama runner failed"}
        with patch("llm.qwen_client.requests.post", return_value=err_resp):
            with self.assertRaises(OllamaInferenceError):
                self.client.generate_sql("prompt text")

    def test_10_response_statistics_captured(self):
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {
            "response": "SELECT COUNT(*) FROM students;",
            "prompt_eval_count": 512,
            "eval_count": 9,
            "load_duration": 2_000_000_000,
            "prompt_eval_duration": 5_500_000_000,
            "eval_duration": 900_000_000,
            "total_duration": 8_400_000_000,
            "done": True,
            "done_reason": "stop",
        }
        with patch("llm.qwen_client.requests.post", return_value=mock_resp):
            self.client.generate_sql("prompt text")
        self.assertEqual(self.client.last_stats["prompt_eval_count"], 512)
        self.assertEqual(self.client.last_stats["eval_count"], 9)
        self.assertEqual(self.client.last_stats["load_duration_s"], 2.0)
        self.assertEqual(self.client.last_stats["prompt_eval_duration_s"], 5.5)


class ControlledFastAPIIntegrationTests(unittest.TestCase):
    """Mocked/controlled FastAPI integration tests using a temporary SQLite DB."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)
        self.patches = [
            patch.object(database_manager, "DATABASE_DIRECTORY", self.tmp_path / "databases"),
            patch.object(database_manager, "DATABASE_PATH", self.tmp_path / "databases" / "nl_to_sql.db"),
            patch.object(uploader, "UPLOAD_DIRECTORY", self.tmp_path / "uploads"),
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

    def _upload_students(self):
        csv_bytes = (
            b"student_id,name,age,department,marks\n"
            b"1,Ravi,20,CSE,85\n"
            b"2,Priya,21,ECE,91\n"
            b"3,Arjun,22,CSE,78\n"
            b"4,Sneha,20,IT,88\n"
            b"5,Kiran,23,ECE,73\n"
        )
        resp = self.client.post("/upload", files={"file": ("students.csv", io.BytesIO(csv_bytes), "text/csv")})
        self.assertEqual(resp.status_code, 200)

    def test_controlled_fake_llm_pipeline_and_error_categories(self):
        self._upload_students()

        class FakeStudentsLLM:
            last_stats = {"model": "fake", "prompt_eval_count": 100, "eval_count": 10}
            num_ctx = 4096
            model_name = "fake"

            def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
                return "SELECT * FROM dataset WHERE department = 'CSE';"

        with patch.object(main, "qwen_client", FakeStudentsLLM()):
            resp = self.client.post("/query", json={"query": "Show all students from the CSE department."})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertEqual([r["name"] for r in data["result"]["rows"]], ["Ravi", "Arjun"])
        self.assertIn("inference_metrics", data)

        # Verify distinct error categories without exposing stack traces.
        with patch.object(main.qwen_client, "generate_sql", side_effect=OllamaConnectionError("offline")):
            r503 = self.client.post("/query", json={"query": "Show all students"})
        self.assertEqual(r503.status_code, 503)
        self.assertEqual(r503.json()["error_category"], "model_unavailable")

        with patch.object(main.qwen_client, "generate_sql", side_effect=OllamaTimeoutError("timed out")):
            r504 = self.client.post("/query", json={"query": "Show all students"})
        self.assertEqual(r504.status_code, 504)
        self.assertEqual(r504.json()["error_category"], "model_timeout")

        with patch.object(main.qwen_client, "generate_sql", side_effect=OllamaInferenceError("bad response")):
            r502 = self.client.post("/query", json={"query": "Show all students"})
        self.assertEqual(r502.status_code, 502)
        self.assertEqual(r502.json()["error_category"], "invalid_model_response")

        with patch.object(
            PromptBuilder,
            "build_prompt",
            side_effect=PromptBudgetExceededError("Too big", estimated_tokens=5000, budget_tokens=3456),
        ):
            r400 = self.client.post("/query", json={"query": "Show all students"})
        self.assertEqual(r400.status_code, 400)
        self.assertEqual(r400.json()["error_category"], "prompt_too_large")


if __name__ == "__main__":
    unittest.main()
