from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main
from database import database_manager
from database.schema_extractor import clear_schema_cache
from dataset import uploader
from intelligence.question_analyzer import QuestionAnalyzer
from intelligence.query_planner import QueryPlanner
from intelligence.relationship_graph import WorkspaceRelationshipGraph
from intelligence.semantic_linker import SemanticColumnLinker
from language.query_processor import QueryProcessor
from llm.prompt_builder import PromptBuilder
from sql.sql_validation_gate import SQLValidationGate
from storage import paths
from storage.registry import DatasetRegistry


class _FakeLLM:
    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.prompts: list[str] = []
        self.model_name = "fake-qwen-p41"
        self.num_ctx = 4096
        self.last_stats = {"model": self.model_name, "elapsed_s": 0.01, "prompt_eval_count": 100, "eval_count": 20}

    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
        self.prompts.append(prompt)
        if not self.responses:
            raise RuntimeError("FakeLLM exhausted")
        return self.responses.pop(0)


def _commerce_schema() -> dict:
    return {
        "_workspace_id": "ws_p41",
        "customers": {
            "workspace_id": "ws_p41",
            "columns": [
                {"name": "customer_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2, 3]},
                {"name": "customer_name", "type": "TEXT", "sample_values": ["Ravi", "Priya", "Kiran"]},
                {"name": "city", "type": "TEXT", "sample_values": ["Vizag", "Hyderabad", "Guntur"]},
                {"name": "region", "type": "TEXT", "sample_values": ["Coastal", "Deccan"]},
                {"name": "total_spent", "type": "REAL", "sample_values": [8200.0, 6400.0, 3100.0]},
            ],
            "foreign_keys": [],
        },
        "products": {
            "workspace_id": "ws_p41",
            "columns": [
                {"name": "product_id", "type": "INTEGER", "primary_key": True, "sample_values": [101, 102, 103]},
                {"name": "product_name", "type": "TEXT", "sample_values": ["Laptop", "Monitor", "Keyboard"]},
                {"name": "price", "type": "REAL", "sample_values": [65000.0, 4500.0, 2200.0]},
                {"name": "sales", "type": "REAL", "sample_values": [130000.0, 18000.0, 11000.0]},
            ],
            "foreign_keys": [],
        },
        "orders": {
            "workspace_id": "ws_p41",
            "columns": [
                {"name": "order_id", "type": "INTEGER", "primary_key": True, "sample_values": [1001, 1002]},
                {"name": "customer_id", "type": "INTEGER", "sample_values": [1, 2]},
                {"name": "order_date", "type": "TEXT", "sample_values": ["2026-01-15", "2026-02-10"]},
                {"name": "order_value", "type": "REAL", "sample_values": [65000.0, 4500.0]},
            ],
            "foreign_keys": [{"column": ["customer_id"], "references_table": "customers", "references_column": ["customer_id"]}],
        },
        "order_items": {
            "workspace_id": "ws_p41",
            "columns": [
                {"name": "item_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2]},
                {"name": "order_id", "type": "INTEGER", "sample_values": [1001, 1002]},
                {"name": "product_id", "type": "INTEGER", "sample_values": [101, 102]},
                {"name": "quantity", "type": "INTEGER", "sample_values": [1, 2]},
            ],
            "foreign_keys": [
                {"column": ["order_id"], "references_table": "orders", "references_column": ["order_id"]},
                {"column": ["product_id"], "references_table": "products", "references_column": ["product_id"]},
            ],
        },
        "regional_sales": {
            "workspace_id": "ws_p41",
            "columns": [
                {"name": "sale_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2, 3]},
                {"name": "region", "type": "TEXT", "sample_values": ["Coastal", "Deccan", "North"]},
                {"name": "sales", "type": "REAL", "sample_values": [7000.0, 6000.0, 12000.0]},
            ],
            "foreign_keys": [],
        },
        "_relationships": [
            {
                "relationship_id": "rel_region_cand",
                "left_table": "customers",
                "left_column": "region",
                "right_table": "regional_sales",
                "right_column": "region",
                "status": "suggested",
                "verified": False,
                "confidence": "medium",
            }
        ],
    }


def _plan(question: str, schema: dict) -> dict:
    proc = QueryProcessor(question, schema).process()
    qa = QuestionAnalyzer(schema).analyze(proc["processed_query"])
    qa["semantic_hints"] = proc.get("semantic_hints") or []
    return QueryPlanner(schema).build_plan(qa)


class Phase41Q2NestedFilterRegressionTests(unittest.TestCase):
    def test_01_q2_single_table_nested_and_or_and_prompt_scoping(self):
        schema = _commerce_schema()
        q = "Show customers from Vizag or Hyderabad who have spent more than 5000."
        proc = QueryProcessor(q, schema).process()
        plan = _plan(q, schema)

        self.assertEqual(plan["tables"], ["customers"])
        self.assertFalse(plan["join"]["required_or_likely"])
        self.assertTrue(plan["plan_validation"]["valid"])
        cond = plan["query_ir"]["conditions"]
        self.assertEqual(cond["logical_operator"], "AND")
        self.assertEqual(cond["conditions"][0]["logical_operator"], "OR")

        prompt = PromptBuilder(
            raw_schema=schema,
            current_question=q,
            semantic_hints=proc["semantic_hints"],
            query_plan=plan,
            model_context_window=4096,
        ).build_prompt()
        self.assertIn("TABLE: customers", prompt)
        self.assertNotIn("TABLE: orders", prompt)
        self.assertNotIn("TABLE: regional_sales", prompt)
        self.assertNotIn("omitted for brevity: order_items", prompt)
        self.assertIn("unrelated table(s) omitted", prompt)
        self.assertIn("structured_filters=((customers.city = 'Vizag' OR customers.city = 'Hyderabad') AND customers.total_spent > 5000)", prompt)

    def test_02_q2_in_equivalence_accepted_and_wrong_values_or_bad_joins_rejected(self):
        schema = _commerce_schema()
        q = "Show customers from Vizag or Hyderabad who have spent more than 5000."
        proc = QueryProcessor(q, schema).process()
        plan = _plan(q, schema)
        gate = SQLValidationGate(schema, approved_relationships=[], query_plan=plan)

        # Equivalent IN clause passes both semantic & consistency gates
        ok_in = gate.validate(
            "SELECT * FROM customers WHERE customers.city IN ('Vizag', 'Hyderabad') AND customers.total_spent > 5000;",
            semantic_hints=proc["semantic_hints"],
        )
        self.assertTrue(ok_in["valid"], ok_in)

        # Equivalent explicit OR passes
        ok_or = gate.validate(
            "SELECT * FROM customers WHERE (city = 'Vizag' OR city = 'Hyderabad') AND total_spent > 5000;",
            semantic_hints=proc["semantic_hints"],
        )
        self.assertTrue(ok_or["valid"], ok_or)

        # Wrong city still rejected
        bad_val = gate.validate(
            "SELECT * FROM customers WHERE customers.city IN ('Vizag', 'Delhi') AND customers.total_spent > 5000;",
            semantic_hints=proc["semantic_hints"],
        )
        self.assertFalse(bad_val["valid"])

        # Unsupported join to regional_sales still rejected by relationship gate
        bad_join = gate.validate(
            "SELECT customers.* FROM customers JOIN regional_sales ON customers.region = regional_sales.region "
            "WHERE customers.city IN ('Vizag', 'Hyderabad') AND customers.total_spent > 5000;",
            semantic_hints=proc["semantic_hints"],
        )
        self.assertFalse(bad_join["valid"])
        self.assertEqual(bad_join["stage"], "relationship")

    def test_03_multi_table_filter_uses_approved_join_path(self):
        schema = _commerce_schema()
        q = "Show customers from Vizag who placed orders after 2026-01-01."
        plan = _plan(q, schema)
        self.assertTrue(plan["join"]["required_or_likely"])
        self.assertEqual(plan["join"]["status"], "approved")
        self.assertIn("customers", plan["tables"])
        self.assertIn("orders", plan["tables"])


class Phase41Q5GroupedSalesRegressionTests(unittest.TestCase):
    def test_04_q5_selects_unique_covering_table_regional_sales(self):
        schema = _commerce_schema()
        q = "Show total sales for each region."
        plan = _plan(q, schema)

        self.assertFalse(plan["needs_clarification"], plan.get("warnings"))
        self.assertEqual(plan["tables"], ["regional_sales"])
        self.assertFalse(plan["join"]["required_or_likely"])
        aggs = plan["query_ir"]["aggregation"]["items"]
        gb = plan["query_ir"]["grouping"]["group_by"]
        self.assertEqual(aggs[0]["function"], "SUM")
        self.assertEqual((aggs[0]["table"], aggs[0]["column"]), ("regional_sales", "sales"))
        self.assertEqual((gb[0]["table"], gb[0]["column"]), ("regional_sales", "region"))

    def test_05_genuine_ambiguity_preserved_when_two_tables_both_cover_concepts(self):
        ambig_schema = {
            "north_sales": {
                "columns": [
                    {"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "region", "type": "TEXT", "sample_values": ["N1", "N2"]},
                    {"name": "sales", "type": "REAL", "sample_values": [100.0, 200.0]},
                ],
                "foreign_keys": [],
            },
            "south_sales": {
                "columns": [
                    {"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "region", "type": "TEXT", "sample_values": ["S1", "S2"]},
                    {"name": "sales", "type": "REAL", "sample_values": [150.0, 250.0]},
                ],
                "foreign_keys": [],
            },
        }
        plan = _plan("Show total sales for each region.", ambig_schema)
        self.assertTrue(plan["needs_clarification"])


class Phase41Q6HavingRegressionTests(unittest.TestCase):
    def test_06_q6_having_plan_not_placed_in_where(self):
        schema = _commerce_schema()
        q = "Show regions where total sales exceed 10000."
        plan = _plan(q, schema)

        self.assertFalse(plan["needs_clarification"], plan.get("warnings"))
        self.assertEqual(plan["tables"], ["regional_sales"])
        self.assertIsNone(plan["query_ir"]["conditions"])
        self.assertFalse(plan["filters"]["needs_filter_interpretation"])
        having = plan["query_ir"]["grouping"]["having"]
        gb = plan["query_ir"]["grouping"]["group_by"]
        self.assertEqual(len(having), 1)
        self.assertEqual((having[0]["function"], having[0]["table"], having[0]["column"], having[0]["operator"], having[0]["value"]),
                         ("SUM", "regional_sales", "sales", ">", 10000))
        self.assertEqual((gb[0]["table"], gb[0]["column"]), ("regional_sales", "region"))

        gate = SQLValidationGate(schema, query_plan=plan)
        ok = gate.validate("SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region HAVING SUM(sales) > 10000")
        self.assertTrue(ok["valid"], ok)

        wrong_where = gate.validate("SELECT region, SUM(sales) AS total_sales FROM regional_sales WHERE sales > 10000 GROUP BY region")
        self.assertFalse(wrong_where["valid"])
        self.assertEqual(wrong_where["stage"], "consistency")

    def test_07_grouped_having_across_approved_join_path(self):
        schema = _commerce_schema()
        q = "Show customer_name where average order_value is above 5000."
        plan = _plan(q, schema)
        self.assertTrue(plan["join"]["required_or_likely"])
        self.assertEqual(plan["join"]["status"], "approved")
        self.assertEqual(plan["query_ir"]["grouping"]["having"][0]["function"], "AVG")
        self.assertEqual(plan["query_ir"]["grouping"]["having"][0]["column"], "order_value")


class Phase41Q7TopNRegressionTests(unittest.TestCase):
    def test_08_q7_top_n_product_sales_plan_and_prompt(self):
        schema = _commerce_schema()
        q = "Show the top 3 products by total sales."
        plan = _plan(q, schema)

        self.assertEqual(plan["operation"], "ranking")
        self.assertEqual(plan["tables"], ["products"])
        self.assertFalse(plan["ambiguous_column_links"])
        self.assertFalse(plan["join"]["required_or_likely"])
        self.assertEqual(plan["aggregation"]["items"][0]["column"], "sales")
        # Prefers descriptive product_name over numeric PK product_id
        self.assertEqual(plan["aggregation"]["group_by"][0]["column"], "product_name")
        self.assertEqual(plan["ordering"]["items"][0]["aggregate_function"], "SUM")
        self.assertEqual(plan["ordering"]["items"][0]["direction"], "DESC")
        self.assertEqual(plan["limiting"]["limit"], 3)

        prompt = PromptBuilder(raw_schema=schema, current_question=q, query_plan=plan).build_prompt()
        self.assertIn("TABLE: products", prompt)
        self.assertNotIn("TABLE: order_items", prompt)
        self.assertNotIn("TABLE: regional_sales", prompt)
        self.assertIn("group_by=products.product_name", prompt)
        self.assertIn("order_by=SUM(sales) DESC", prompt)

    def test_09_q7_unapproved_join_or_wrong_formula_rejected_while_valid_accepted(self):
        schema = _commerce_schema()
        q = "Show the top 3 products by total sales."
        plan = _plan(q, schema)
        gate = SQLValidationGate(schema, approved_relationships=[], query_plan=plan)

        ok = gate.validate("SELECT product_name, SUM(sales) AS total_sales FROM products GROUP BY product_name ORDER BY total_sales DESC LIMIT 3")
        self.assertTrue(ok["valid"], ok)

        bad_join = gate.validate(
            "SELECT products.product_id, products.product_name, SUM(order_items.quantity * products.price) AS total_sales "
            "FROM products JOIN order_items ON products.product_id = order_items.product_id "
            "JOIN orders ON order_items.order_id = orders.order_id "
            "JOIN regional_sales ON orders.order_id = regional_sales.sale_id "
            "GROUP BY products.product_id, products.product_name ORDER BY total_sales DESC LIMIT 3"
        )
        self.assertFalse(bad_join["valid"])

    def test_10_multitable_top_n_when_sales_lives_on_child_table(self):
        # Dataset-agnostic check: when products table does NOT have a 'sales' column
        # and 'order_items' has 'line_total' + FK to products, planner uses approved JOIN!
        split_schema = {
            "_workspace_id": "ws_split",
            "products": {
                "columns": [
                    {"name": "product_id", "type": "INTEGER", "primary_key": True},
                    {"name": "product_name", "type": "TEXT", "sample_values": ["ItemA", "ItemB"]},
                ],
                "foreign_keys": [],
            },
            "order_lines": {
                "columns": [
                    {"name": "line_id", "type": "INTEGER", "primary_key": True},
                    {"name": "product_id", "type": "INTEGER"},
                    {"name": "sales", "type": "REAL", "sample_values": [500.0, 900.0]},
                ],
                "foreign_keys": [{"column": ["product_id"], "references_table": "products", "references_column": ["product_id"]}],
            },
        }
        plan = _plan("Show the top 3 products by total sales.", split_schema)
        self.assertTrue(plan["join"]["required_or_likely"])
        self.assertEqual(plan["join"]["status"], "approved")
        self.assertEqual(set(plan["tables"]), {"products", "order_lines"})
        self.assertEqual(plan["aggregation"]["items"][0]["table"], "order_lines")


class Phase41SemanticRankingAndFakeLLMPipelineTests(unittest.TestCase):
    def test_11_semantic_linker_score_clamping_does_not_create_false_ambiguity(self):
        schema = _commerce_schema()
        linker = SemanticColumnLinker(schema)
        res = linker.link(
            "Show the top 3 products by total sales.",
            intent={"primary_intent": "ranking", "intents": ["sum", "ranking", "sort"]},
            mentioned_tables=["products"],
        )
        self.assertFalse(res["ambiguous_links"])
        self.assertEqual(res["selected_columns"][0]["table"], "products")
        self.assertEqual(res["selected_columns"][0]["column"], "sales")

    def test_12_fakellm_end_to_end_q2_q5_q6_q7_execute_cleanly(self):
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
                ws = reg.create_workspace("P41 FakeLLM", workspace_id="ws_p41_fake")
                db_path = Path(ws["database_path"])
                with closing(sqlite3.connect(db_path)) as conn:
                    conn.execute("PRAGMA foreign_keys = ON")
                    conn.execute("CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, customer_name TEXT, city TEXT, region TEXT, total_spent REAL)")
                    conn.execute("CREATE TABLE products (product_id INTEGER PRIMARY KEY, product_name TEXT, price REAL, sales REAL)")
                    conn.execute("CREATE TABLE regional_sales (sale_id INTEGER PRIMARY KEY, region TEXT, sales REAL)")
                    conn.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", [
                        (1, "Ravi", "Vizag", "Coastal", 8200.0),
                        (2, "Priya", "Hyderabad", "Deccan", 6400.0),
                        (3, "Kiran", "Vizag", "Coastal", 3100.0),
                    ])
                    conn.executemany("INSERT INTO products VALUES (?, ?, ?, ?)", [
                        (101, "Laptop", 65000.0, 130000.0),
                        (102, "Monitor", 4500.0, 18000.0),
                        (103, "Keyboard", 2200.0, 11000.0),
                        (104, "Mouse", 800.0, 4000.0),
                    ])
                    conn.executemany("INSERT INTO regional_sales VALUES (?, ?, ?)", [
                        (1, "Coastal", 7000.0),
                        (2, "Coastal", 6000.0),
                        (3, "North", 12000.0),
                    ])
                    conn.commit()
                for t, rc, cc in [("customers", 3, 5), ("products", 4, 4), ("regional_sales", 3, 3)]:
                    reg.register_dataset("ws_p41_fake", f"{t}.csv", "", "", "test", t, rc, cc)

                main.dataset_registry = reg
                main.active_workspace_id = "ws_p41_fake"
                main.current_database_path = str(db_path)
                main.qwen_client = _FakeLLM([
                    "SELECT * FROM customers WHERE customers.city IN ('Vizag', 'Hyderabad') AND customers.total_spent > 5000;",
                    "SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region;",
                    "SELECT region, SUM(sales) AS total_sales FROM regional_sales GROUP BY region HAVING SUM(sales) > 10000;",
                    "SELECT product_name, SUM(sales) AS total_sales FROM products GROUP BY product_name ORDER BY total_sales DESC LIMIT 3;",
                ])

                with TestClient(main.app) as client:
                    from tests.auth_test_helper import make_admin_headers
                    make_admin_headers(client)
                    r_q2 = client.post("/query", json={"query": "Show customers from Vizag or Hyderabad who have spent more than 5000.", "workspace_id": "ws_p41_fake"}).json()
                    self.assertTrue(r_q2["success"], r_q2)
                    self.assertEqual([r["customer_name"] for r in r_q2["result"]["rows"]], ["Ravi", "Priya"])

                    r_q5 = client.post("/query", json={"query": "Show total sales for each region.", "workspace_id": "ws_p41_fake"}).json()
                    self.assertTrue(r_q5["success"], r_q5)

                    r_q6 = client.post("/query", json={"query": "Show regions where total sales exceed 10000.", "workspace_id": "ws_p41_fake"}).json()
                    self.assertTrue(r_q6["success"], r_q6)
                    self.assertEqual(len(r_q6["result"]["rows"]), 2)

                    r_q7 = client.post("/query", json={"query": "Show the top 3 products by total sales.", "workspace_id": "ws_p41_fake"}).json()
                    self.assertTrue(r_q7["success"], r_q7)
                    self.assertEqual([r["product_name"] for r in r_q7["result"]["rows"]], ["Laptop", "Monitor", "Keyboard"])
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

    def test_13_having_different_numeric_fields_and_ambiguous_grouping(self):
        schema = _commerce_schema()
        p_avg = _plan("Show city where average total_spent is below 7000.", schema)
        self.assertEqual(p_avg["aggregation"]["having"][0]["function"], "AVG")
        self.assertEqual(p_avg["aggregation"]["having"][0]["column"], "total_spent")
        self.assertEqual(p_avg["aggregation"]["having"][0]["operator"], "<")
        self.assertEqual(p_avg["aggregation"]["having"][0]["value"], 7000)

        ambig_grp_schema = {
            "t1": {
                "columns": [
                    {"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "region", "type": "TEXT", "sample_values": ["A", "B"]},
                    {"name": "revenue", "type": "REAL", "sample_values": [100.0, 200.0]},
                ],
                "foreign_keys": [],
            },
            "t2": {
                "columns": [
                    {"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "region", "type": "TEXT", "sample_values": ["C", "D"]},
                    {"name": "revenue", "type": "REAL", "sample_values": [300.0, 400.0]},
                ],
                "foreign_keys": [],
            },
        }
        p_amb = _plan("Show regions where total revenue exceeds 200.", ambig_grp_schema)
        self.assertTrue(p_amb["needs_clarification"])

    def test_14_join_induced_duplicate_aggregation_risk_detected(self):
        schema = _commerce_schema()
        schema["_persisted_relationships"] = [
            {
                "relationship_id": "rel_ord_cust",
                "source_table": "orders",
                "source_column": "customer_id",
                "target_table": "customers",
                "target_column": "customer_id",
                "left_table": "orders",
                "left_column": "customer_id",
                "right_table": "customers",
                "right_column": "customer_id",
                "cardinality": "many-to-one",
                "status": "declared",
                "verified": True,
                "confidence": "declared",
                "confidence_score": 1.0,
            }
        ]
        p_risk = _plan("Show total total_spent for each customer_name with order_date after 2026-01-01.", schema)
        self.assertTrue(p_risk["join"]["required_or_likely"])
        self.assertTrue(p_risk["aggregation"]["multi_table_risk"])
        self.assertTrue(p_risk["query_ir"]["aggregation"]["multi_table_risk"])


if __name__ == "__main__":
    unittest.main()
