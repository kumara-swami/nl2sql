from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main
from database import database_manager
from database.schema_extractor import clear_schema_cache
from dataset import uploader
from evaluation.evaluator import EvaluationRecord, QueryEvaluator
from intelligence.question_analyzer import QuestionAnalyzer
from intelligence.query_planner import QueryPlanner
from language.query_processor import QueryProcessor
from sql.sql_consistency import SQLPlanConsistencyValidator
from sql.sql_validation_gate import SQLValidationGate
from storage import paths
from storage.registry import DatasetRegistry


class _FakeLLM:
    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.prompts: list[str] = []
        self.model_name = "fake-qwen-p411"
        self.num_ctx = 4096
        self.last_stats = {"model": self.model_name, "elapsed_s": 0.01, "prompt_eval_count": 100, "eval_count": 20}

    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
        self.prompts.append(prompt)
        if not self.responses:
            raise RuntimeError("FakeLLM exhausted")
        return self.responses.pop(0)


def _commerce_schema() -> dict:
    return {
        "_workspace_id": "ws_p411",
        "customers": {
            "workspace_id": "ws_p411",
            "columns": [
                {"name": "customer_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2, 3]},
                {"name": "customer_name", "type": "TEXT", "sample_values": ["Ravi", "Priya", "Kiran"]},
                {"name": "city", "type": "TEXT", "sample_values": ["Vizag", "Hyderabad", "Guntur"]},
                {"name": "region", "type": "TEXT", "sample_values": ["Coastal", "Deccan", "North"]},
                {"name": "total_spent", "type": "REAL", "sample_values": [8200.0, 6400.0, 3100.0]},
            ],
            "foreign_keys": [],
        },
        "products": {
            "workspace_id": "ws_p411",
            "columns": [
                {"name": "product_id", "type": "INTEGER", "primary_key": True, "sample_values": [101, 102]},
                {"name": "product_name", "type": "TEXT", "sample_values": ["Laptop", "Monitor"]},
                {"name": "price", "type": "REAL", "sample_values": [65000.0, 4500.0]},
                {"name": "sales", "type": "REAL", "sample_values": [130000.0, 18000.0]},
            ],
            "foreign_keys": [],
        },
        "orders": {
            "workspace_id": "ws_p411",
            "columns": [
                {"name": "order_id", "type": "INTEGER", "primary_key": True, "sample_values": [1001, 1002]},
                {"name": "customer_id", "type": "INTEGER", "sample_values": [1, 2]},
                {"name": "order_date", "type": "TEXT", "sample_values": ["2026-01-15", "2026-02-10"]},
                {"name": "order_value", "type": "REAL", "sample_values": [65000.0, 4500.0]},
            ],
            "foreign_keys": [{"column": ["customer_id"], "references_table": "customers", "references_column": ["customer_id"]}],
        },
        "regional_sales": {
            "workspace_id": "ws_p411",
            "columns": [
                {"name": "sale_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2, 3]},
                {"name": "region", "type": "TEXT", "sample_values": ["Coastal", "Deccan", "North"]},
                {"name": "sales", "type": "REAL", "sample_values": [7000.0, 6000.0, 12000.0]},
            ],
            "foreign_keys": [],
        },
    }


def _plan(question: str, schema: dict) -> dict:
    proc = QueryProcessor(question, schema).process()
    qa = QuestionAnalyzer(schema).analyze(proc["processed_query"])
    qa["semantic_hints"] = proc.get("semantic_hints") or []
    return QueryPlanner(schema).build_plan(qa)


class Phase411BooleanEquivalenceTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()

    def test_01_parenthesized_and_commutative_or_in_and_accepted(self):
        q = "Show customers from Vizag or Hyderabad who have spent more than 5000."
        plan = _plan(q, self.schema)

        for sql in [
            "SELECT * FROM customers WHERE (city = 'Vizag' OR city = 'Hyderabad') AND total_spent > 5000",
            "SELECT * FROM customers WHERE total_spent > 5000 AND (city = 'Hyderabad' OR city = 'Vizag')",
            "SELECT * FROM customers c WHERE ((c.city = 'Vizag' OR customers.city = 'Hyderabad')) AND 5000 < c.total_spent",
            "SELECT * FROM customers WHERE city IN ('Vizag', 'Hyderabad') AND total_spent > 5000",
        ]:
            res = SQLPlanConsistencyValidator(sql, plan, self.schema).validate()
            self.assertTrue(res["valid"], f"Expected valid for {sql!r}: {res}")

    def test_02_invalid_boolean_precedence_rejected(self):
        q = "Show customers from Vizag or Hyderabad who have spent more than 5000."
        plan = _plan(q, self.schema)
        bad_sql = "SELECT * FROM customers WHERE city = 'Vizag' OR city = 'Hyderabad' AND total_spent > 5000;"
        res = SQLValidationGate(self.schema, query_plan=plan).validate(bad_sql)
        self.assertFalse(res["valid"])
        self.assertEqual(res["stage"], "consistency")

    def test_03_multiple_nested_logical_groups_preserved_and_bad_precedence_rejected(self):
        q = "Show customers from Vizag or Hyderabad who are in Coastal or Deccan"
        plan = _plan(q, self.schema)
        good_both_or = "SELECT * FROM customers WHERE (city = 'Vizag' OR city = 'Hyderabad') AND (region = 'Coastal' OR region = 'Deccan')"
        good_mixed_in = "SELECT * FROM customers WHERE city IN ('Vizag', 'Hyderabad') AND (region = 'Coastal' OR region = 'Deccan')"
        bad_unparen = "SELECT * FROM customers WHERE city = 'Vizag' OR city = 'Hyderabad' AND region = 'Coastal' OR region = 'Deccan'"

        self.assertTrue(SQLPlanConsistencyValidator(good_both_or, plan, self.schema).validate()["valid"])
        self.assertTrue(SQLPlanConsistencyValidator(good_mixed_in, plan, self.schema).validate()["valid"])
        self.assertFalse(SQLPlanConsistencyValidator(bad_unparen, plan, self.schema).validate()["valid"])

    def test_04_deep_nested_between_and_or_precedence(self):
        # Use explicit OR(different columns) inside AND to verify non-IN OR precedence
        q = "Show customers from Vizag or whose total_spent > 5000 and region = 'Coastal'"
        plan = _plan(q, self.schema)
        # Verify manual mixed multi-group QueryIR comparison rejects re-bracketed AST
        plan["query_ir"]["conditions"] = {
            "logical_operator": "AND",
            "conditions": [
                {
                    "logical_operator": "OR",
                    "conditions": [
                        {"table": "customers", "column": "city", "operator": "=", "value": "Vizag"},
                        {"table": "customers", "column": "region", "operator": "=", "value": "Coastal"},
                    ],
                },
                {"table": "customers", "column": "total_spent", "operator": ">", "value": 5000},
            ],
        }
        good = "SELECT * FROM customers WHERE (city = 'Vizag' OR region = 'Coastal') AND total_spent > 5000"
        bad = "SELECT * FROM customers WHERE city = 'Vizag' OR region = 'Coastal' AND total_spent > 5000"
        self.assertTrue(SQLPlanConsistencyValidator(good, plan, self.schema).validate()["valid"])
        self.assertFalse(SQLPlanConsistencyValidator(bad, plan, self.schema).validate()["valid"])

    def test_05_deterministic_query_ir_boolean_repair_guarded_and_revalidated(self):
        q = "Show customers from Vizag or Hyderabad who have spent more than 5000."
        plan = _plan(q, self.schema)

        # Safe case: SQL has exact leaves with dropped parentheses -> repaired cleanly
        bad_prec = "SELECT * FROM customers WHERE city = 'Vizag' OR city = 'Hyderabad' AND total_spent > 5000;"
        repaired = main._repair_boolean_where_from_query_ir(bad_prec, plan, self.schema)
        self.assertIsNotNone(repaired)
        revalidated = SQLValidationGate(self.schema, query_plan=plan).validate(repaired)
        self.assertTrue(revalidated["valid"], revalidated)

        # Unsafe cases: wrong literal value or unrequested extra column -> repair refuses!
        wrong_val = "SELECT * FROM customers WHERE city = 'Vizag' OR city = 'Delhi' AND total_spent > 5000;"
        self.assertIsNone(main._repair_boolean_where_from_query_ir(wrong_val, plan, self.schema))
        extra_col = "SELECT * FROM customers WHERE city = 'Vizag' OR city = 'Hyderabad' AND total_spent > 5000 AND region = 'North';"
        self.assertIsNone(main._repair_boolean_where_from_query_ir(extra_col, plan, self.schema))


class Phase411HavingSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()

    def test_06_case_a_having_without_select_aggregate_allowed(self):
        q = "Show regions where total sales exceed 10000."
        plan = _plan(q, self.schema)

        self.assertEqual(plan["query_ir"]["aggregation"]["items"], [])
        self.assertEqual(plan["query_ir"]["grouping"]["group_by"][0]["column"], "region")
        self.assertEqual(plan["query_ir"]["grouping"]["having"][0]["function"], "SUM")

        sql_only_region = "SELECT region FROM regional_sales GROUP BY region HAVING SUM(sales) > 10000;"
        sql_with_agg = "SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region HAVING SUM(sales) > 10000;"
        sql_alias_having = "SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region HAVING total_sales > 10000;"
        sql_flipped_having = "SELECT region FROM regional_sales GROUP BY region HAVING 10000 < SUM(sales);"

        for sql in (sql_only_region, sql_with_agg, sql_alias_having, sql_flipped_having):
            gate = SQLValidationGate(
                self.schema,
                query_plan=plan,
                extra_validators={
                    "aggregation": lambda s, p=plan: main._validate_aggregation_intent(s, q, self.schema, query_plan=p),
                },
            ).validate(sql)
            self.assertTrue(gate["valid"], f"Expected valid for {sql!r}: {gate}")

        # Wrong optional aggregate in SELECT still rejected
        wrong_sel_agg = "SELECT region, AVG(sales) FROM regional_sales GROUP BY region HAVING SUM(sales) > 10000;"
        self.assertFalse(SQLValidationGate(self.schema, query_plan=plan).validate(wrong_sel_agg)["valid"])

    def test_07_case_b_group_totals_require_select_aggregate(self):
        q = "Show total sales for each region."
        plan = _plan(q, self.schema)
        self.assertEqual(len(plan["query_ir"]["aggregation"]["items"]), 1)

        ok_sql = "SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region;"
        missing_agg_sql = "SELECT region FROM regional_sales GROUP BY region;"
        self.assertTrue(SQLValidationGate(self.schema, query_plan=plan).validate(ok_sql)["valid"])
        self.assertFalse(SQLValidationGate(self.schema, query_plan=plan).validate(missing_agg_sql)["valid"])

    def test_08_case_c_qualifying_groups_and_totals_require_both_select_and_having(self):
        q = "Show regions and their total sales where total sales exceed 10000."
        plan = _plan(q, self.schema)
        self.assertEqual(len(plan["query_ir"]["aggregation"]["items"]), 1)
        self.assertEqual(len(plan["query_ir"]["grouping"]["having"]), 1)

        ok_sql = "SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region HAVING SUM(sales) > 10000;"
        missing_select_agg = "SELECT region FROM regional_sales GROUP BY region HAVING SUM(sales) > 10000;"
        missing_having = "SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region;"

        self.assertTrue(SQLValidationGate(self.schema, query_plan=plan).validate(ok_sql)["valid"])
        self.assertFalse(SQLValidationGate(self.schema, query_plan=plan).validate(missing_select_agg)["valid"])
        self.assertFalse(SQLValidationGate(self.schema, query_plan=plan).validate(missing_having)["valid"])

    def test_09_having_negative_checks_target_function_threshold_operator_groupby(self):
        q = "Show regions where total sales exceed 10000."
        plan = _plan(q, self.schema)
        gate = SQLValidationGate(self.schema, query_plan=plan)

        invalid_candidates = [
            "SELECT region FROM regional_sales GROUP BY region HAVING SUM(sale_id) > 10000;",   # wrong target col
            "SELECT region FROM regional_sales GROUP BY region HAVING AVG(sales) > 10000;",     # wrong agg fn
            "SELECT region FROM regional_sales GROUP BY region HAVING SUM(sales) > 5000;",      # wrong threshold
            "SELECT region FROM regional_sales GROUP BY region HAVING SUM(sales) < 10000;",     # wrong operator
            "SELECT region FROM regional_sales WHERE sales > 10000 GROUP BY region;",           # missing HAVING
            "SELECT sale_id FROM regional_sales GROUP BY sale_id HAVING SUM(sales) > 10000;",   # invalid GROUP BY
            "SELECT region FROM regional_sales GROUP BY region, sales HAVING SUM(sales) > 10000;",  # extra GROUP BY
        ]
        for sql in invalid_candidates:
            res = gate.validate(sql)
            self.assertFalse(res["valid"], f"Expected rejection for invalid candidate: {sql}")

    def test_10_multitable_having_without_select_aggregate_accepted(self):
        q = "Show customer_name where average order_value is above 5000."
        plan = _plan(q, self.schema)
        self.assertTrue(plan["join"]["required_or_likely"])
        self.assertEqual(plan["query_ir"]["aggregation"]["items"], [])

        sql = (
            "SELECT c.customer_name FROM customers c "
            "JOIN orders o ON c.customer_id = o.customer_id "
            "GROUP BY c.customer_name HAVING AVG(o.order_value) > 5000;"
        )
        res = SQLValidationGate(
            self.schema,
            approved_relationships=plan["join"]["verified_relationships"],
            query_plan=plan,
            extra_validators={
                "aggregation": lambda s: main._validate_aggregation_intent(s, q, self.schema, query_plan=plan),
            },
        ).validate(sql)
        self.assertTrue(res["valid"], res)


class Phase411EndToEndAndMetricIntegrityTests(unittest.TestCase):
    def test_11_fakellm_end_to_end_q2_precedence_repair_and_q6_without_sum_projection(self):
        clear_schema_cache()
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp).resolve()
            old_env = os.environ.get(paths.ENV_DATA_DIR)
            old_reg = main.dataset_registry
            old_ws = main.active_workspace_id
            old_db = main.current_database_path
            old_llm = main.qwen_client
            os.environ[paths.ENV_DATA_DIR] = str(staging)
            database_manager.refresh_storage_paths()
            uploader.refresh_upload_directory()
            try:
                reg = DatasetRegistry(staging / "databases" / "registry.db")
                reg.ensure_default_workspace()
                ws = reg.create_workspace("P411 FakeLLM", workspace_id="ws_p411_fake")
                db_path = Path(ws["database_path"])
                with closing(sqlite3.connect(db_path)) as conn:
                    conn.execute("CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, customer_name TEXT, city TEXT, region TEXT, total_spent REAL)")
                    conn.execute("CREATE TABLE regional_sales (sale_id INTEGER PRIMARY KEY, region TEXT, sales REAL)")
                    conn.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", [
                        (1, "Ravi", "Vizag", "Coastal", 8200.0),
                        (2, "Priya", "Hyderabad", "Deccan", 6400.0),
                        (3, "Kiran", "Vizag", "Coastal", 3100.0),
                    ])
                    conn.executemany("INSERT INTO regional_sales VALUES (?, ?, ?)", [
                        (1, "Coastal", 7000.0),
                        (2, "Coastal", 6000.0),
                        (3, "Deccan", 5500.0),
                        (4, "North", 12000.0),
                    ])
                    conn.commit()
                for t, rc, cc in [("customers", 3, 5), ("regional_sales", 4, 3)]:
                    reg.register_dataset("ws_p411_fake", f"{t}.csv", "", "", "test", t, rc, cc)

                main.dataset_registry = reg
                main.active_workspace_id = "ws_p411_fake"
                main.current_database_path = str(db_path)
                main.qwen_client = _FakeLLM([
                    # Q2: initial + 1 retry both omit parens -> deterministic Query-IR Boolean repair fixes + revalidates
                    "SELECT * FROM customers WHERE city = 'Vizag' OR city = 'Hyderabad' AND total_spent > 5000;",
                    "SELECT * FROM customers WHERE city = 'Vizag' OR city = 'Hyderabad' AND total_spent > 5000;",
                    # Q6: Case A valid SQL without SUM(sales) in SELECT -> executes immediately with 0 retries
                    "SELECT region FROM regional_sales GROUP BY region HAVING SUM(sales) > 10000;",
                ])

                with TestClient(main.app) as client:
                    from tests.auth_test_helper import make_admin_headers
                    make_admin_headers(client)
                    r_q2 = client.post("/query", json={
                        "query": "Show customers from Vizag or Hyderabad who have spent more than 5000.",
                        "workspace_id": "ws_p411_fake",
                    }).json()
                    self.assertTrue(r_q2["success"], r_q2)
                    self.assertTrue(r_q2["deterministic_repair_used"])
                    # Must NOT return Kiran (Vizag, 3100.0)
                    self.assertEqual([r["customer_name"] for r in r_q2["result"]["rows"]], ["Ravi", "Priya"])

                    r_q6 = client.post("/query", json={
                        "query": "Show regions where total sales exceed 10000.",
                        "workspace_id": "ws_p411_fake",
                    }).json()
                    self.assertTrue(r_q6["success"], r_q6)
                    self.assertEqual(r_q6["sql_correction"]["attempts"], 0)
                    self.assertEqual([r["region"] for r in r_q6["result"]["rows"]], ["Coastal", "North"])
            finally:
                main.dataset_registry = old_reg
                main.active_workspace_id = old_ws
                main.current_database_path = old_db
                main.qwen_client = old_llm
                if old_env is None:
                    os.environ.pop(paths.ENV_DATA_DIR, None)
                else:
                    os.environ[paths.ENV_DATA_DIR] = old_env
                database_manager.refresh_storage_paths()
                uploader.refresh_upload_directory()
                clear_schema_cache()

    def test_12_evaluator_exact_match_denominator_consistency(self):
        ev = QueryEvaluator()
        ev.add_record(EvaluationRecord(question="q1", mode="live_qwen", expected_sql="SELECT 1", generated_sql="SELECT 1", sql_valid=True, execution_ok=True, execution_accurate=True))
        ev.add_record(EvaluationRecord(question="q2", mode="live_qwen", expected_sql="SELECT 2", generated_sql=None, sql_valid=False, execution_ok=False, execution_accurate=False))
        summary = ev.summarize("live_qwen")
        # Both records have expected_sql -> denominator is 2 (0.5), NOT 1 (1.0)
        self.assertEqual(summary["sql_generation"]["exact_match_rate"], 0.5)


if __name__ == "__main__":
    unittest.main()
