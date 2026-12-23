from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402
from database import database_manager  # noqa: E402
from database.query_executor import QueryExecutor  # noqa: E402
from database.schema_extractor import extract_schema  # noqa: E402
from intelligence.schema_analyzer import SchemaAnalyzer  # noqa: E402
from language.query_processor import QueryProcessor  # noqa: E402
from llm.qwen_client import QwenClient  # noqa: E402
from sql.sql_corrector import SQLCorrector  # noqa: E402
from sql.sql_generator import SQLGenerator  # noqa: E402
from sql.sql_validation_gate import SQLValidationGate  # noqa: E402


class FakeLLM:
    def __init__(self, responses: list[str] | None = None):
        self.responses = list(responses or [])
        self.calls: list[tuple[str, int]] = []

    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
        self.calls.append((prompt, max_new_tokens))
        return self.responses.pop(0)


class SQLValidatorRegressionTests(unittest.TestCase):
    def setUp(self):
        self.single_schema = {
            "dataset": {
                "columns": [
                    {"name": "NAME ", "type": "TEXT"},
                    {"name": "AGE", "type": "BIGINT"},
                    {"name": "CITY", "type": "TEXT"},
                ],
                "foreign_keys": [],
            },
            "_relationships": [],
        }
        self.multi_schema = {
            "hospital": {
                "columns": [
                    {"name": "NAME ", "type": "TEXT"},
                    {"name": "AGE", "type": "BIGINT"},
                    {"name": "DISEASE", "type": "TEXT"},
                ],
                "foreign_keys": [],
            },
            "hospital_data_1": {
                "columns": [
                    {"name": "NAME ", "type": "TEXT"},
                    {"name": "DISEASE", "type": "TEXT"},
                    {"name": "H.NAME", "type": "TEXT"},
                ],
                "foreign_keys": [],
            },
            "_relationships": [],
        }

    def test_valid_unqualified_single_table_column_and_semantic_hints(self):
        gate = SQLValidationGate(self.single_schema)
        hints = [
            {"type": "categorical_value", "table": "dataset", "column": "CITY", "operator": "=", "value": "VISAKHAPATNAM"},
            {"type": "numeric_condition", "table": "dataset", "column": "AGE", "operator": ">", "value": 16},
        ]
        res_simple = gate.validate('SELECT "NAME " FROM dataset')
        self.assertTrue(res_simple["valid"])

        res_filtered = gate.validate(
            'SELECT "NAME ", AGE FROM dataset WHERE CITY = \'VISAKHAPATNAM\' AND AGE > 16',
            semantic_hints=hints,
        )
        self.assertTrue(res_filtered["valid"], res_filtered)

    def test_valid_qualified_single_table_column(self):
        gate = SQLValidationGate(self.single_schema)
        hints = [{"type": "categorical_value", "table": "dataset", "column": "CITY", "operator": "=", "value": "GUNTUR"}]
        res = gate.validate(
            'SELECT dataset."NAME " FROM dataset WHERE dataset.CITY = \'GUNTUR\'',
            semantic_hints=hints,
        )
        self.assertTrue(res["valid"], res)

    def test_invalid_column_in_single_table_query(self):
        gate = SQLValidationGate(self.single_schema)
        res = gate.validate("SELECT UNKNOWN_COL FROM dataset")
        self.assertFalse(res["valid"])
        self.assertEqual(res["stage"], "schema")

    def test_valid_alias_qualified_column(self):
        gate = SQLValidationGate(self.multi_schema)
        hints = [{"type": "numeric_condition", "table": "hospital", "column": "AGE", "operator": ">", "value": 16}]
        res = gate.validate(
            'SELECT h."NAME ", hd."H.NAME" FROM hospital h '
            'JOIN hospital_data_1 hd ON h."NAME " = hd."NAME " WHERE h.AGE > 16',
            semantic_hints=hints,
        )
        self.assertTrue(res["valid"], res)

    def test_valid_unqualified_column_in_multi_table_when_unambiguous(self):
        gate = SQLValidationGate(self.multi_schema)
        hints = [{"type": "numeric_condition", "table": "hospital", "column": "AGE", "operator": ">", "value": 16}]
        res = gate.validate(
            'SELECT h."NAME ", hd."H.NAME" FROM hospital h '
            'JOIN hospital_data_1 hd ON h."NAME " = hd."NAME " WHERE AGE > 16',
            semantic_hints=hints,
        )
        self.assertTrue(res["valid"], res)

    def test_ambiguous_unqualified_column_in_multi_table_rejected(self):
        gate = SQLValidationGate(self.multi_schema)
        res = gate.validate(
            'SELECT h."NAME " FROM hospital h '
            'JOIN hospital_data_1 hd ON h."NAME " = hd."NAME " WHERE DISEASE = \'FEVER\''
        )
        self.assertFalse(res["valid"])
        self.assertEqual(res["stage"], "schema")
        self.assertIn("DISEASE", res["details"]["ambiguous_columns"])

    def test_nonexistent_table_and_nonexistent_column_rejected(self):
        gate = SQLValidationGate(self.single_schema)
        res_table = gate.validate("SELECT * FROM missing_table")
        self.assertFalse(res_table["valid"])
        self.assertEqual(res_table["stage"], "schema")
        self.assertIn("missing_table", res_table["details"]["missing_tables"])

        res_col = gate.validate("SELECT d.NO_SUCH_COL FROM dataset d")
        self.assertFalse(res_col["valid"])
        self.assertEqual(res_col["stage"], "schema")


class DatabaseLifecycleTests(unittest.TestCase):
    def test_repeated_query_execution_and_failure_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "life.db"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE items (id INTEGER, price REAL)")
            conn.execute("INSERT INTO items VALUES (1, 10.5), (2, 20.0)")
            conn.commit()
            conn.close()

            executor = QueryExecutor(db_path)
            for _ in range(10):
                ok = executor.execute("SELECT * FROM items")
                self.assertTrue(ok["success"])
                err_syntax = executor.execute("SELECT * FROM missing_tbl")
                self.assertFalse(err_syntax["success"])
                err_auth = executor.execute("DELETE FROM items")
                self.assertFalse(err_auth["success"])

            # Verify temp dir cleans up cleanly with no open SQLite file locks.

    def test_sqlalchemy_engines_dispose_and_allow_temp_cleanup_on_windows(self):
        for _ in range(3):
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                db_dir = tmp_path / "databases"
                db_path = db_dir / "nl_to_sql.db"
                with patch.object(database_manager, "DATABASE_DIRECTORY", db_dir), \
                     patch.object(database_manager, "DATABASE_PATH", db_path):
                    df1 = pd.DataFrame({"id": [1, 2], "salary": [50000, 60000]})
                    _, eng1 = database_manager.create_database(df1, table_name="employees")
                    database_manager.dispose_engine(eng1)

                    df2 = pd.DataFrame({"id": [1, 2], "dept": ["Eng", "Ops"]})
                    _, eng2 = database_manager.add_dataset_table(df2, table_name="departments")
                    database_manager.dispose_engine(eng2)

                    schema = extract_schema(str(db_path))
                    self.assertIn("employees", schema)
                    self.assertIn("departments", schema)

                    analyzer = SchemaAnalyzer(str(db_path))
                    try:
                        profile = analyzer.analyze(schema)
                        self.assertEqual(profile["tables"]["employees"]["row_count"], 2)
                    finally:
                        analyzer.close()


class SemanticHintAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.hr_schema = {
            "employees": {
                "columns": [
                    {"name": "id", "type": "INTEGER", "sample_values": ["1", "2"]},
                    {"name": "age", "type": "INTEGER", "sample_values": ["22", "35"]},
                    {"name": "salary", "type": "REAL", "sample_values": ["45000", "75000"]},
                    {"name": "quantity", "type": "INTEGER", "sample_values": ["5", "12"]},
                    {"name": "marks", "type": "INTEGER", "sample_values": ["80", "90"]},
                    {"name": "price", "type": "REAL", "sample_values": ["100", "250"]},
                    {"name": "zip_code", "type": "TEXT", "sample_values": ["522001", "530001"]},
                ]
            }
        }

    def test_bare_or_unlabelled_number_does_not_attach_to_unrelated_columns(self):
        for q in [
            "Show records with 25",
            "Show items greater than 25",
            "25 కంటే ఎక్కువ ఉన్న రికార్డులు చూపించు",
        ]:
            hints = QueryProcessor(q, self.hr_schema).process()["semantic_hints"]
            self.assertEqual(hints, [], f"Unexpected hints for {q!r}: {hints}")

    def test_explicit_column_filters_work_across_domains(self):
        cases = [
            ("Show employees with salary greater than 50000", "salary", ">", 50000),
            ("Find orders where quantity >= 10", "quantity", ">=", 10),
            ("List students with marks less than 40", "marks", "<", 40),
            ("Show products with price at most 99.5", "price", "<=", 99.5),
            ("Show records with age is greater than 25", "age", ">", 25),
        ]
        for query, expected_col, expected_op, expected_val in cases:
            hints = QueryProcessor(query, self.hr_schema).process()["semantic_hints"]
            self.assertEqual(len(hints), 1, f"Failed for {query!r}: {hints}")
            self.assertEqual(hints[0]["column"], expected_col)
            self.assertEqual(hints[0]["operator"], expected_op)
            self.assertEqual(hints[0]["value"], expected_val)

    def test_age_semantic_cue_requires_unique_age_column(self):
        hints_en = QueryProcessor("How many are older than 20?", self.hr_schema).process()["semantic_hints"]
        self.assertEqual(len(hints_en), 1)
        self.assertEqual(hints_en[0]["column"], "age")
        self.assertEqual(hints_en[0]["operator"], ">")
        self.assertEqual(hints_en[0]["value"], 20)

        hints_te = QueryProcessor("16 సంవత్సరాల కంటే ఎక్కువ వయస్సు ఉన్నవారు", self.hr_schema).process()["semantic_hints"]
        self.assertEqual(len(hints_te), 1)
        self.assertEqual(hints_te[0]["column"], "age")

        ambiguous_age_schema = {
            "cohort": {
                "columns": [
                    {"name": "min_age", "type": "INTEGER", "sample_values": ["10"]},
                    {"name": "max_age", "type": "INTEGER", "sample_values": ["50"]},
                ]
            }
        }
        self.assertEqual(
            QueryProcessor("Show people older than 20", ambiguous_age_schema).process()["semantic_hints"],
            [],
        )


class QwenResponseParsingTests(unittest.TestCase):
    def setUp(self):
        self.client = QwenClient()

    def test_strips_markdown_and_trailing_prose(self):
        raw = "Here is the query:\n```sql\nSELECT * FROM dataset;\n```\nNote: This returns all records."
        self.assertEqual(self.client.clean_sql(raw), "SELECT * FROM dataset;")

    def test_preserves_clarification_marker_even_with_select_word(self):
        raw = "NEEDS_CLARIFICATION: cannot determine which table to SELECT from."
        cleaned = self.client.clean_sql(raw)
        self.assertEqual(cleaned, "NEEDS_CLARIFICATION")

        gen = SQLGenerator(FakeLLM([cleaned]))
        with self.assertRaises(ValueError):
            gen.generate("show data", {"needs_clarification": False}, {"dataset": {"columns": []}})

    def test_preserves_multiple_statements_so_validator_rejects_them(self):
        raw = "```sql\nSELECT * FROM dataset; DROP TABLE dataset;\n```"
        cleaned = self.client.clean_sql(raw)
        self.assertIn("DROP TABLE dataset", cleaned)
        gate = SQLValidationGate({"dataset": {"columns": [{"name": "id"}]}})
        res = gate.validate(cleaned)
        self.assertFalse(res["valid"])

    def test_non_sql_output_and_empty_responses_handled_safely(self):
        self.assertEqual(self.client.clean_sql("   "), "")
        self.assertEqual(self.client.clean_sql(None), "")

        non_sql = self.client.clean_sql("I cannot answer that question.")
        gate = SQLValidationGate({"dataset": {"columns": [{"name": "id"}]}})
        res = gate.validate(non_sql)
        self.assertFalse(res["valid"])

        corrector = SQLCorrector(FakeLLM(["NEEDS_CLARIFICATION: ambiguous"]))
        corr_res = corrector.correct("q", {}, {"dataset": {"columns": []}}, "SELECT bad FROM dataset")
        self.assertFalse(corr_res["valid"])
        self.assertTrue(corr_res["needs_clarification"])

    def test_health_endpoint_non_blocking_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig_db_dir = database_manager.DATABASE_DIRECTORY
            orig_db_path = database_manager.DATABASE_PATH
            orig_ws_id = main.active_workspace_id
            orig_cur_db = main.current_database_path
            orig_cur_schema = main.current_schema
            try:
                database_manager.DATABASE_DIRECTORY = tmp_path / "databases"
                database_manager.DATABASE_PATH = database_manager.DATABASE_DIRECTORY / "nl_to_sql.db"
                main.active_workspace_id = "default"
                main.current_database_path = None
                main.current_schema = None
                with patch.object(
                    main.qwen_client,
                    "check_status",
                    return_value={"connected": False, "model_available": False, "model": "qwen2.5:1.5b", "error": "offline"},
                ):
                    with TestClient(main.app) as client:
                        resp = client.get("/health")
                        self.assertEqual(resp.status_code, 200)
                        data = resp.json()
                        self.assertEqual(data["status"], "ok")
                        self.assertFalse(data["ollama"]["connected"])
                        self.assertTrue((tmp_path / "databases" / "registry.db").exists())
            finally:
                database_manager.DATABASE_DIRECTORY = orig_db_dir
                database_manager.DATABASE_PATH = orig_db_path
                main.active_workspace_id = orig_ws_id
                main.current_database_path = orig_cur_db
                main.current_schema = orig_cur_schema


if __name__ == "__main__":
    unittest.main()
