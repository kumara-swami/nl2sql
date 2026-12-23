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
from database.schema_extractor import clear_schema_cache, extract_schema
from dataset import uploader
from evaluation.evaluator import EvaluationRecord, QueryEvaluator
from intelligence.intent_classifier import IntentClassifier
from intelligence.query_ir import QueryIR
from intelligence.query_plan_validator import QueryPlanValidator
from intelligence.query_planner import QueryPlanner
from intelligence.query_understanding import QueryUnderstandingEngine, parse_explicit_date
from intelligence.question_analyzer import QuestionAnalyzer
from llm.prompt_builder import PromptBuilder, PromptBudgetExceededError
from result.result_processor import ResultProcessor
from sql.sql_consistency import SQLPlanConsistencyValidator
from sql.sql_corrector import SQLCorrector
from sql.sql_validation_gate import SQLValidationGate
from sql.sql_validator import SQLValidator
from storage import paths
from storage.registry import DatasetRegistry


class _FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []
        self.model_name = "fake-qwen-test"
        self.num_ctx = 4096
        self.last_stats = {"model": self.model_name, "elapsed_s": 0.01, "prompt_eval_count": 100, "eval_count": 20}

    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
        self.prompts.append(prompt)
        if not self.responses:
            raise RuntimeError("FakeLLM exhausted")
        return self.responses.pop(0)


def _commerce_schema() -> dict:
    return {
        "_workspace_id": "ws_eval",
        "customers": {
            "workspace_id": "ws_eval",
            "columns": [
                {"name": "customer_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2, 3]},
                {"name": "customer_name", "type": "TEXT", "sample_values": ["Ravi", "Priya", "Kiran"]},
                {"name": "city", "type": "TEXT", "sample_values": ["Vizag", "Hyderabad", "Vijayawada", "Guntur"]},
                {"name": "department", "type": "TEXT", "sample_values": ["CSE", "ECE", "MECH"]},
                {"name": "age", "type": "INTEGER", "sample_values": [22, 28, 35]},
                {"name": "salary", "type": "REAL", "sample_values": [35000.0, 55000.0, 80000.0]},
                {"name": "total_spent", "type": "REAL", "sample_values": [2000.0, 6500.0, 9000.0]},
                {"name": "email", "type": "TEXT", "sample_values": ["ravi@example.com"]},
                {"name": "region", "type": "TEXT", "sample_values": ["South", "North"]},
                {"name": "marks", "type": "INTEGER", "sample_values": [75, 85, 92]},
            ],
            "foreign_keys": [],
        },
        "products": {
            "workspace_id": "ws_eval",
            "columns": [
                {"name": "product_id", "type": "INTEGER", "primary_key": True, "sample_values": [101, 102]},
                {"name": "product_name", "type": "TEXT", "sample_values": ["Laptop", "Mouse", "Keyboard"]},
                {"name": "price", "type": "REAL", "sample_values": [1500.0, 4500.0, 65000.0]},
                {"name": "sales", "type": "REAL", "sample_values": [5000.0, 12000.0]},
                {"name": "category", "type": "TEXT", "sample_values": ["Electronics", "Accessories"]},
            ],
            "foreign_keys": [],
        },
        "orders": {
            "workspace_id": "ws_eval",
            "columns": [
                {"name": "order_id", "type": "INTEGER", "primary_key": True, "sample_values": [10, 11]},
                {"name": "customer_id", "type": "INTEGER", "sample_values": [1, 2]},
                {"name": "product_id", "type": "INTEGER", "sample_values": [101, 102]},
                {"name": "order_date", "type": "DATE", "inferred_type": "temporal", "sample_values": ["2026-01-15", "2026-03-10"]},
                {"name": "order_value", "type": "REAL", "sample_values": [1500.0, 3200.0]},
                {"name": "quantity", "type": "INTEGER", "sample_values": [1, 3, 5]},
            ],
            "foreign_keys": [
                {"column": ["customer_id"], "references_table": "customers", "references_column": ["customer_id"]},
                {"column": ["product_id"], "references_table": "products", "references_column": ["product_id"]},
            ],
        },
    }


def _build_plan(question: str, schema: dict | None = None, reference_date: str | None = None) -> dict:
    sch = schema or _commerce_schema()
    analysis = QuestionAnalyzer(sch).analyze(question)
    if reference_date is not None:
        analysis["reference_date"] = reference_date
    return QueryPlanner(sch).build_plan(analysis)


class GroupAIntentAndIRTests(unittest.TestCase):
    def setUp(self):
        self.clf = IntentClassifier()
        self.schema = _commerce_schema()

    def test_01_simple_retrieval(self):
        res = self.clf.classify("Show all customers")
        self.assertEqual(res["primary_intent"], "lookup")
        ir = QueryIR.from_dict(_build_plan("Show all customers", self.schema)["query_ir"])
        self.assertEqual(ir.primary_intent, "lookup")

    def test_02_projection(self):
        plan = _build_plan("Show customer_name and city from customers", self.schema)
        proj = [p["column"] for p in plan["query_ir"]["projection"]["items"]]
        self.assertIn("customer_name", proj)
        self.assertIn("city", proj)

    def test_03_filter(self):
        res = self.clf.classify("Show customers from Vizag")
        self.assertIn("filter", res["intents"])

    def test_04_sorting(self):
        res = self.clf.classify("List customers ordered by salary descending")
        self.assertIn("sort", res["intents"])
        self.assertEqual(res["sort_direction_hint"], "DESC")
        self.assertNotIn("ranking", res["intents"])

    def test_05_top_n_ranking_distinct_from_max(self):
        res = self.clf.classify("Show the top 5 highest-paid customers")
        self.assertEqual(res["primary_intent"], "ranking")
        self.assertIn("ranking", res["intents"])
        self.assertNotIn("maximum", res["intents"])
        self.assertEqual(res["limit_hint"], 5)

    def test_06_maximum_scalar_aggregation(self):
        res = self.clf.classify("Find the maximum product price")
        self.assertEqual(res["primary_intent"], "maximum")
        self.assertNotIn("ranking", res["intents"])
        self.assertIsNone(res["limit_hint"])

    def test_07_grouped_maximum(self):
        res = self.clf.classify("Show the highest salary of each department")
        self.assertIn("group", res["intents"])
        self.assertIn("maximum", res["intents"])
        self.assertNotIn("ranking", res["intents"])

    def test_08_average_aggregation(self):
        plan = _build_plan("What is the average order_value?", self.schema)
        aggs = plan["query_ir"]["aggregation"]["items"]
        self.assertEqual(aggs[0]["function"], "AVG")
        self.assertEqual(aggs[0]["column"], "order_value")

    def test_09_group_by(self):
        plan = _build_plan("Show total sales for each region", self.schema)
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["function"], "SUM")
        self.assertEqual(plan["query_ir"]["grouping"]["group_by"][0]["column"], "region")

    def test_10_having(self):
        plan = _build_plan("Show departments whose average marks are above 80", self.schema)
        having = plan["query_ir"]["grouping"]["having"]
        self.assertEqual(len(having), 1)
        self.assertEqual(having[0]["function"], "AVG")
        self.assertEqual(having[0]["operator"], ">")
        self.assertEqual(having[0]["value"], 80)

    def test_11_distinct(self):
        plan = _build_plan("List distinct city values from customers", self.schema)
        self.assertTrue(plan["distinct"])
        self.assertTrue(plan["query_ir"]["projection"]["distinct"])

    def test_12_date_range_intent(self):
        res = self.clf.classify("Show orders placed between 2026-01-01 and 2026-03-31")
        self.assertIn("date_filter", res["intents"])
        self.assertIn("range", res["intents"])

    def test_13_nested_logical_conditions(self):
        res = self.clf.classify("Show customers from Vizag or Hyderabad who have total_spent more than 5000")
        self.assertIn("nested_logic", res["intents"])

    def test_14_ambiguous_query_preserved(self):
        sch = {
            "t": {
                "columns": [
                    {"name": "created_at", "type": "DATE", "sample_values": ["2026-01-01"]},
                    {"name": "shipped_at", "type": "DATE", "sample_values": ["2026-01-05"]},
                ],
                "foreign_keys": [],
            }
        }
        plan = _build_plan("Show records after 2026-01-01", sch)
        self.assertTrue(plan["needs_clarification"])
        self.assertEqual(plan["clarification_type"], "ambiguous_date_column")

    def test_15_conflicting_intent_signals(self):
        res = self.clf.classify("Show top 5 maximum salary ascending descending")
        self.assertTrue(res["ambiguous_intents"])
        self.assertGreaterEqual(len(res["conflicting_signals"]), 1)
        plan = _build_plan("Show top 5 maximum salary", self.schema)
        self.assertTrue(plan["needs_clarification"])
        self.assertEqual(plan["clarification_type"], "conflicting_intent")


class GroupBFilterExtractionTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()
        self.eng = QueryUnderstandingEngine(self.schema)

    def _conds(self, q: str) -> dict:
        plan = _build_plan(q, self.schema)
        return plan["query_ir"]["conditions"]

    def test_16_equality(self):
        c = self._conds("Show customers from Vizag")
        self.assertEqual(c["conditions"][0]["column"], "city")
        self.assertEqual(c["conditions"][0]["operator"], "=")
        self.assertEqual(c["conditions"][0]["value"], "Vizag")

    def test_17_inequality(self):
        c = self._conds("Show customers whose age != 25")
        self.assertEqual(c["conditions"][0]["operator"], "!=")
        self.assertEqual(c["conditions"][0]["value"], 25)

    def test_18_greater_than(self):
        c = self._conds("Show customers whose age greater than 25")
        self.assertEqual(c["conditions"][0]["operator"], ">")
        self.assertEqual(c["conditions"][0]["value"], 25)

    def test_19_less_than(self):
        c = self._conds("Show customers whose salary below 50000")
        self.assertEqual(c["conditions"][0]["column"], "salary")
        self.assertEqual(c["conditions"][0]["operator"], "<")

    def test_20_between(self):
        c = self._conds("Show products priced between 1000 and 5000")
        leaf = c["conditions"][0]
        self.assertEqual(leaf["column"], "price")
        self.assertEqual(leaf["operator"], "BETWEEN")
        self.assertEqual(leaf["value"], 1000)
        self.assertEqual(leaf["value_end"], 5000)

    def test_21_in_list(self):
        c = self._conds("Show customers from Vizag, Hyderabad or Vijayawada")
        leaf = c["conditions"][0]
        self.assertEqual(leaf["column"], "city")
        self.assertEqual(leaf["operator"], "IN")
        self.assertEqual(leaf["values"], ["Vizag", "Hyderabad", "Vijayawada"])

    def test_22_not_in(self):
        c = self._conds("Show customers not in CSE, ECE")
        leaf = c["conditions"][0]
        self.assertEqual(leaf["operator"], "NOT IN")
        self.assertEqual(leaf["values"], ["CSE", "ECE"])

    def test_23_like(self):
        c = self._conds("Find product_name containing the word laptop")
        leaf = c["conditions"][0]
        self.assertEqual(leaf["column"], "product_name")
        self.assertEqual(leaf["operator"], "LIKE")
        self.assertEqual(leaf["value"], "%laptop%")

    def test_24_is_null(self):
        c = self._conds("Show customers without a department")
        leaf = c["conditions"][0]
        self.assertEqual(leaf["column"], "department")
        self.assertEqual(leaf["operator"], "IS NULL")

    def test_25_is_not_null(self):
        c = self._conds("Show customers with a known email")
        leaf = c["conditions"][0]
        self.assertEqual(leaf["column"], "email")
        self.assertEqual(leaf["operator"], "IS NOT NULL")

    def test_26_and(self):
        c = self._conds("Show customers where age > 25 and salary >= 30000")
        self.assertEqual(c["logical_operator"], "AND")
        self.assertEqual(len(c["conditions"]), 2)

    def test_27_or(self):
        c = self._conds("Show customers from CSE or ECE")
        self.assertEqual(c["logical_operator"], "OR")
        self.assertEqual(len(c["conditions"]), 2)

    def test_28_nested_and_or(self):
        c = self._conds("Show customers older than 25 who are in CSE or ECE")
        self.assertEqual(c["logical_operator"], "AND")
        self.assertEqual(c["conditions"][0]["column"], "age")
        self.assertEqual(c["conditions"][1]["logical_operator"], "OR")

    def test_29_not_exclusion(self):
        c = self._conds("Show customers not from CSE")
        self.assertEqual(c["conditions"][0]["operator"], "!=")
        self.assertEqual(c["conditions"][0]["value"], "CSE")

    def test_30_mixed_data_types(self):
        c = self._conds("Show customers from Vizag who have total_spent > 5000")
        self.assertEqual(c["logical_operator"], "AND")
        cols = {leaf["column"]: leaf["data_type"] for leaf in c["conditions"]}
        self.assertEqual(cols["city"], "text")
        self.assertEqual(cols["total_spent"], "real")

    def test_31_invalid_filter_values_rejected(self):
        plan = _build_plan("Show customers where salary > 'notanumber'", self.schema)
        self.assertTrue(plan["needs_clarification"])
        self.assertFalse(plan["plan_validation"]["valid"])

    def test_32_unknown_filter_column_rejected(self):
        plan = _build_plan("Show customers where nonexistent_col > 100", self.schema)
        self.assertTrue(plan["needs_clarification"])
        self.assertFalse(plan["plan_validation"]["valid"])


class GroupCDateInterpretationTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()

    def test_33_explicit_date_equality(self):
        plan = _build_plan("Show orders placed on 2026-01-15", self.schema)
        df = plan["query_ir"]["date_expressions"]["filters"][0]
        self.assertEqual(df["kind"], "exact")
        self.assertEqual(df["start_date"], "2026-01-15")

    def test_34_date_range(self):
        plan = _build_plan("Show orders placed between 2026-01-01 and 2026-03-31", self.schema)
        df = plan["query_ir"]["date_expressions"]["filters"][0]
        self.assertEqual(df["kind"], "range")
        self.assertEqual(df["start_date"], "2026-01-01")
        self.assertEqual(df["end_date"], "2026-03-31")

    def test_35_before_date(self):
        plan = _build_plan("Show orders before 2026-06-01", self.schema)
        df = plan["query_ir"]["date_expressions"]["filters"][0]
        self.assertEqual(df["kind"], "before")
        self.assertEqual(df["end_date"], "2026-06-01")

    def test_36_after_date(self):
        plan = _build_plan("Show orders after 1 January 2026", self.schema)
        df = plan["query_ir"]["date_expressions"]["filters"][0]
        self.assertEqual(df["kind"], "after")
        self.assertEqual(df["start_date"], "2026-01-01")

    def test_37_month_filter(self):
        plan = _build_plan("Show orders in March 2026", self.schema)
        df = plan["query_ir"]["date_expressions"]["filters"][0]
        self.assertEqual(df["kind"], "month")
        self.assertEqual(df["start_date"], "2026-03-01")
        self.assertEqual(df["end_date"], "2026-03-31")

    def test_38_year_filter(self):
        plan = _build_plan("Show orders from 2026", self.schema)
        df = plan["query_ir"]["date_expressions"]["filters"][0]
        self.assertEqual(df["kind"], "year")
        self.assertEqual(df["year"], 2026)

    def test_39_invalid_date(self):
        iso, err = parse_explicit_date("2026-02-30")
        self.assertIsNone(iso)
        self.assertIsNotNone(err)
        plan = _build_plan("Show orders after 2026-02-30", self.schema)
        self.assertTrue(plan["needs_clarification"])
        self.assertFalse(plan["plan_validation"]["valid"])

    def test_40_ambiguous_date_column(self):
        sch = {
            "events": {
                "columns": [
                    {"name": "created_at", "type": "DATE", "sample_values": ["2026-01-01"]},
                    {"name": "updated_at", "type": "DATE", "sample_values": ["2026-02-01"]},
                ],
                "foreign_keys": [],
            }
        }
        plan = _build_plan("Show events after 2026-01-10", sch)
        self.assertTrue(plan["needs_clarification"])
        self.assertEqual(plan["clarification_type"], "ambiguous_date_column")

    def test_41_unsupported_date_format(self):
        plan = _build_plan("Show orders after 2026.03.15", self.schema)
        self.assertTrue(plan["needs_clarification"])
        self.assertFalse(plan["plan_validation"]["valid"])


class GroupDAggregationAndGroupingTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()

    def test_42_count_star(self):
        plan = _build_plan("How many customers are in the dataset?", self.schema)
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["function"], "COUNT")
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["column"], "*")

    def test_43_count_column(self):
        plan = _build_plan("Count email in customers", self.schema)
        agg = plan["query_ir"]["aggregation"]["items"][0]
        self.assertEqual(agg["function"], "COUNT")
        self.assertEqual(agg["column"], "email")

    def test_44_count_distinct(self):
        plan = _build_plan("How many unique city values in customers?", self.schema)
        agg = plan["query_ir"]["aggregation"]["items"][0]
        self.assertEqual(agg["function"], "COUNT")
        self.assertEqual(agg["column"], "city")
        self.assertTrue(agg["distinct"])

    def test_45_sum(self):
        plan = _build_plan("What is the total salary?", self.schema)
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["function"], "SUM")
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["column"], "salary")

    def test_46_avg(self):
        plan = _build_plan("What is the average price?", self.schema)
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["function"], "AVG")
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["column"], "price")

    def test_47_min(self):
        plan = _build_plan("Find the minimum age", self.schema)
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["function"], "MIN")
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["column"], "age")

    def test_48_max(self):
        plan = _build_plan("Find the maximum price", self.schema)
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["function"], "MAX")
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["column"], "price")

    def test_49_group_by(self):
        plan = _build_plan("Show total sales for each region", self.schema)
        self.assertEqual(plan["query_ir"]["grouping"]["group_by"][0]["column"], "region")

    def test_50_having(self):
        plan = _build_plan("Show regions where total sales exceed 10000", self.schema)
        h = plan["query_ir"]["grouping"]["having"][0]
        self.assertEqual(h["function"], "SUM")
        self.assertEqual(h["column"], "sales")
        self.assertEqual(h["operator"], ">")
        self.assertEqual(h["value"], 10000)

    def test_51_multi_table_aggregation_risk_detected(self):
        sch = _commerce_schema()
        sch["_declared_relationships"] = [
            {
                "relationship_id": "rel_ord_cust",
                "workspace_id": "ws_eval",
                "source_table": "orders",
                "source_column": "customer_id",
                "target_table": "customers",
                "target_column": "customer_id",
                "relationship_type": "declared_foreign_key",
                "cardinality": "many-to-one",
                "status": "declared",
                "verified": True,
            }
        ]
        plan = _build_plan("Show total salary for each order_id across customers and orders", sch)
        self.assertTrue(plan["aggregation"]["multi_table_risk"])

    def test_52_numeric_target_compatibility(self):
        plan = _build_plan("What is the average salary?", self.schema)
        self.assertTrue(plan["plan_validation"]["valid"])

    def test_53_categorical_aggregation_rejection(self):
        plan = _build_plan("What is the average city of customers?", self.schema)
        self.assertTrue(plan["needs_clarification"])
        self.assertFalse(plan["plan_validation"]["valid"])

    def test_54_aggregation_with_filters(self):
        plan = _build_plan("What is the average marks in CSE?", self.schema)
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["column"], "marks")
        self.assertEqual(plan["query_ir"]["conditions"]["conditions"][0]["value"], "CSE")

    def test_55_aggregation_alias_resolution(self):
        plan = _build_plan("What is the average order value?", self.schema)
        agg = plan["query_ir"]["aggregation"]["items"][0]
        self.assertEqual(agg["column"], "order_value")
        self.assertEqual(agg["alias"], "avg_order_value")


class GroupERankingAndOrderingTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()

    def test_56_top_n_descending(self):
        plan = _build_plan("Show the top 3 products by total sales", self.schema)
        self.assertEqual(plan["limiting"]["limit"], 3)
        self.assertTrue(plan["limiting"]["is_top_n"])
        self.assertEqual(plan["ordering"]["items"][0]["direction"], "DESC")

    def test_57_bottom_n_ascending(self):
        plan = _build_plan("Show the lowest 3 price products", self.schema)
        self.assertEqual(plan["limiting"]["limit"], 3)
        self.assertTrue(plan["limiting"]["is_top_n"])
        self.assertEqual(plan["ordering"]["items"][0]["direction"], "ASC")

    def test_58_ordinary_sorting_without_limit(self):
        plan = _build_plan("Show customers ordered by salary descending", self.schema)
        self.assertIsNone(plan["limiting"])
        self.assertEqual(plan["ordering"]["items"][0]["column"], "salary")
        self.assertEqual(plan["ordering"]["items"][0]["direction"], "DESC")

    def test_59_max_scalar_versus_top_n_distinction(self):
        p_max = _build_plan("Find the maximum product price", self.schema)
        p_top = _build_plan("Show the five most expensive products", self.schema)
        self.assertEqual(p_max["operation"], "maximum")
        self.assertIsNone(p_max["limiting"])
        self.assertEqual(p_top["operation"], "ranking")
        self.assertEqual(p_top["limiting"]["limit"], 5)

    def test_60_grouped_ranking(self):
        plan = _build_plan("Show top 3 products by total sales", self.schema)
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["function"], "SUM")
        self.assertGreaterEqual(len(plan["query_ir"]["grouping"]["group_by"]), 1)
        self.assertEqual(plan["limiting"]["limit"], 3)

    def test_61_multiple_sort_fields(self):
        plan = _build_plan("Show customers ordered by department ascending, salary descending", self.schema)
        ords = plan["query_ir"]["ordering"]
        self.assertEqual(len(ords), 2)
        self.assertEqual((ords[0]["column"], ords[0]["direction"]), ("department", "ASC"))
        self.assertEqual((ords[1]["column"], ords[1]["direction"]), ("salary", "DESC"))

    def test_62_projection_preservation_during_ranking(self):
        plan = _build_plan("Show customer_name ordered by salary descending", self.schema)
        proj_cols = [p["column"] for p in plan["query_ir"]["projection"]["items"]]
        self.assertIn("customer_name", proj_cols)

    def test_63_invalid_limit(self):
        plan = _build_plan("Show top 0 products by price", self.schema)
        self.assertTrue(plan["needs_clarification"])
        self.assertFalse(plan["plan_validation"]["valid"])

    def test_64_tie_related_ambiguity(self):
        plan = _build_plan("Show top 3 customers by salary including ties", self.schema)
        self.assertTrue(plan["needs_clarification"])
        self.assertEqual(plan["clarification_type"], "ranking_tie_ambiguity")


class GroupFSubqueryAndCTETests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()
        self.schema["_declared_relationships"] = [
            {
                "relationship_id": "rel_ord_cust",
                "workspace_id": "ws_eval",
                "source_table": "orders",
                "source_column": "customer_id",
                "target_table": "customers",
                "target_column": "customer_id",
                "relationship_type": "declared_foreign_key",
                "status": "declared",
                "verified": True,
            }
        ]

    def test_65_in_subquery_validation(self):
        sql = "SELECT customer_name FROM customers WHERE customer_id IN (SELECT customer_id FROM orders)"
        gate = SQLValidationGate(self.schema).validate(sql)
        self.assertTrue(gate["valid"])

    def test_66_exists_detection_and_validation(self):
        plan = _build_plan("Customers who have placed at least one order", self.schema)
        self.assertTrue(any(s["pattern"] == "exists" for s in plan["subqueries"]))
        sql = "SELECT customer_name FROM customers c WHERE EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.customer_id)"
        self.assertTrue(SQLValidationGate(self.schema, query_plan=plan).validate(sql)["valid"])

    def test_67_not_exists_detection_and_validation(self):
        plan = _build_plan("Customers who have never placed an order", self.schema)
        self.assertTrue(any(s["pattern"] == "not_exists" for s in plan["subqueries"]))
        sql = "SELECT customer_name FROM customers c WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.customer_id)"
        self.assertTrue(SQLValidationGate(self.schema, query_plan=plan).validate(sql)["valid"])

    def test_68_aggregate_subquery(self):
        plan = _build_plan("Products whose price is higher than the average product price", self.schema)
        self.assertEqual(plan["subqueries"][0]["pattern"], "aggregate_scalar")
        sql = "SELECT product_name, price FROM products WHERE price > (SELECT AVG(price) FROM products)"
        self.assertTrue(SQLValidationGate(self.schema, query_plan=plan).validate(sql)["valid"])

    def test_69_simple_cte_schema_valid(self):
        sql = (
            "WITH region_sales AS (SELECT region, SUM(salary) AS tot_sal FROM customers GROUP BY region) "
            "SELECT region_sales.region, region_sales.tot_sal FROM region_sales WHERE region_sales.tot_sal > 1000"
        )
        self.assertTrue(SQLValidationGate(self.schema).validate(sql)["valid"])

    def test_70_cte_and_derived_table_column_lineage(self):
        bad_cte_col = (
            "WITH sub AS (SELECT region FROM customers) "
            "SELECT sub.nonexistent_field FROM sub"
        )
        res = SQLValidator(bad_cte_col, self.schema).validate_schema()
        self.assertFalse(res["valid"])

    def test_71_invalid_nested_table_rejected(self):
        sql = "SELECT customer_name FROM customers WHERE customer_id IN (SELECT id FROM ghost_table)"
        self.assertFalse(SQLValidator(sql, self.schema).validate_schema()["valid"])

    def test_72_unsupported_nested_join_rejected(self):
        # Join between orders and customers using unapproved column pair inside EXISTS subquery
        sql = (
            "SELECT customer_name FROM customers WHERE EXISTS ("
            "SELECT 1 FROM orders JOIN products ON orders.order_id = products.product_id)"
        )
        self.assertFalse(SQLValidator(sql, self.schema).validate_relationships()["valid"])


class GroupGQueryPlanValidationTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()
        self.val = QueryPlanValidator(self.schema, workspace_id="ws_eval")

    def _base_plan(self) -> dict:
        return _build_plan("Show customer_name from customers", self.schema)

    def test_73_valid_plan(self):
        res = self.val.validate(self._base_plan())
        self.assertTrue(res["valid"])

    def test_74_missing_table(self):
        p = self._base_plan()
        p["query_ir"]["tables"]["required_tables"] = ["missing_tbl"]
        self.assertFalse(self.val.validate(p)["valid"])

    def test_75_missing_column(self):
        p = self._base_plan()
        p["query_ir"]["projection"]["items"].append({"table": "customers", "column": "ghost_col"})
        self.assertFalse(self.val.validate(p)["valid"])

    def test_76_unapproved_join(self):
        p = self._base_plan()
        p["join"]["required_or_likely"] = True
        p["join"]["status"] = "needs_confirmation"
        self.assertFalse(self.val.validate(p)["valid"])

    def test_77_aggregation_mismatch(self):
        p = self._base_plan()
        p["query_ir"]["aggregation"]["items"] = [{"function": "SUM", "table": "customers", "column": "city"}]
        self.assertFalse(self.val.validate(p)["valid"])

    def test_78_invalid_data_type_filter(self):
        p = self._base_plan()
        p["query_ir"]["conditions"] = {
            "logical_operator": "AND",
            "conditions": [{"table": "customers", "column": "age", "operator": ">", "value": "twenty"}],
        }
        self.assertFalse(self.val.validate(p)["valid"])

    def test_79_inconsistent_grouping_having_without_agg(self):
        p = self._base_plan()
        p["query_ir"]["grouping"]["having"] = [
            {"function": "SUM", "table": "customers", "column": "salary", "operator": ">", "value": 1000}
        ]
        self.assertFalse(self.val.validate(p)["valid"])

    def test_80_invalid_sorting(self):
        p = self._base_plan()
        p["query_ir"]["ordering"] = [{"table": "customers", "column": "missing_sort_col", "direction": "SIDEWAYS"}]
        self.assertFalse(self.val.validate(p)["valid"])

    def test_81_invalid_limit(self):
        p = self._base_plan()
        p["query_ir"]["limiting"] = {"limit": 5000, "is_top_n": True}
        self.assertFalse(self.val.validate(p)["valid"])

    def test_82_cross_workspace_table(self):
        p = self._base_plan()
        p["query_ir"]["metadata"]["workspace_id"] = "other_ws"
        self.assertFalse(self.val.validate(p)["valid"])

    def test_83_ambiguous_column_mapping(self):
        p = self._base_plan()
        p["query_ir"]["confidence"] = [{"field_name": "date_column", "status": "ambiguous", "candidates": ["a", "b"]}]
        res = self.val.validate(p)
        self.assertFalse(res["valid"])
        self.assertTrue(res["requires_clarification"])


class GroupHSQLPlanConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()

    def _check(self, question: str, sql: str, extra_proj: list[str] | None = None) -> dict:
        plan = _build_plan(question, self.schema)
        if extra_proj is not None:
            plan["requested_projection"] = extra_proj
        return SQLPlanConsistencyValidator(sql, plan, self.schema).validate()

    def test_84_correct_projection(self):
        self.assertTrue(self._check("Show customer_name and city", "SELECT customer_name, city FROM customers", ["customer_name", "city"])["valid"])

    def test_85_missing_requested_projection(self):
        self.assertFalse(self._check("Show customer_name and city", "SELECT customer_name FROM customers", ["customer_name", "city"])["valid"])

    def test_86_missing_filter(self):
        self.assertFalse(self._check("Show customers from Vizag", "SELECT customer_name FROM customers")["valid"])

    def test_87_extra_filter(self):
        self.assertFalse(self._check("Show customers from Vizag", "SELECT customer_name FROM customers WHERE city = 'Vizag' AND age > 99")["valid"])

    def test_88_and_or_mismatch(self):
        q = "Show customers older than 25 who are in CSE or ECE"
        bad_sql = "SELECT * FROM customers WHERE (age > 25 AND department = 'CSE') OR department = 'ECE'"
        good_sql = "SELECT * FROM customers WHERE age > 25 AND (department = 'CSE' OR department = 'ECE')"
        self.assertFalse(self._check(q, bad_sql)["valid"])
        self.assertTrue(self._check(q, good_sql)["valid"])

    def test_89_correct_aggregation(self):
        self.assertTrue(self._check("What is the average price?", "SELECT AVG(price) FROM products")["valid"])

    def test_90_wrong_aggregate_target(self):
        self.assertFalse(self._check("What is the average price?", "SELECT AVG(sales) FROM products")["valid"])

    def test_91_incorrect_group_by(self):
        self.assertFalse(self._check("Show total sales for each region", "SELECT SUM(sales) FROM products")["valid"])

    def test_92_incorrect_having(self):
        q = "Show regions where total sales exceed 10000"
        self.assertFalse(self._check(q, "SELECT region, SUM(sales) FROM products GROUP BY region")["valid"])

    def test_93_incorrect_sorting_direction(self):
        self.assertFalse(self._check("Show customers ordered by salary descending", "SELECT * FROM customers ORDER BY salary ASC")["valid"])

    def test_94_incorrect_limit(self):
        q = "Show the top 3 products by total sales"
        self.assertFalse(self._check(q, "SELECT product_name, SUM(sales) FROM products GROUP BY product_name ORDER BY SUM(sales) DESC LIMIT 5")["valid"])

    def test_95_unsupported_join(self):
        sch = _commerce_schema()
        sch["orders"]["foreign_keys"] = []
        sch["_persisted_relationships"] = []
        sql = "SELECT c.customer_name, o.order_value FROM customers c JOIN orders o ON c.customer_id = o.customer_id"
        self.assertFalse(SQLValidator(sql, sch).validate_relationships()["valid"])

    def test_96_valid_equivalent_sql_structure(self):
        q = "Show products priced between 1000 and 5000"
        eq_sql = "SELECT product_name, price FROM products WHERE price >= 1000 AND price <= 5000"
        self.assertTrue(self._check(q, eq_sql)["valid"])

    def test_97_cte_and_alias_validation(self):
        q = "Show total sales for each region"
        cte_sql = (
            "WITH r AS (SELECT region, SUM(sales) AS total_sales FROM products GROUP BY region) "
            "SELECT region, total_sales FROM r"
        )
        # Note: customers.region vs products.sales across unjoined tables if checked naively -> check single table schema
        single_sch = {"sales_tbl": {"columns": [{"name": "region", "type": "TEXT"}, {"name": "sales", "type": "REAL"}], "foreign_keys": []}}
        plan = _build_plan(q, single_sch)
        cte_sql_valid = (
            "WITH r AS (SELECT region, SUM(sales) AS total_sales FROM sales_tbl GROUP BY region) "
            "SELECT r.region, r.total_sales FROM r"
        )
        self.assertTrue(SQLValidationGate(single_sch, query_plan=plan).validate(cte_sql_valid)["valid"])


class GroupIRegressionAndIntegrationTests(unittest.TestCase):
    def setUp(self):
        clear_schema_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.staging = Path(self._tmp.name).resolve()
        self._orig_env = os.environ.get(paths.ENV_DATA_DIR)
        self._orig_db_dir = database_manager.DATABASE_DIRECTORY
        self._orig_db_path = database_manager.DATABASE_PATH
        self._orig_up_dir = uploader.UPLOAD_DIRECTORY
        self._orig_reg = main.dataset_registry
        self._orig_ws = main.active_workspace_id
        self._orig_qwen = main.qwen_client

        os.environ[paths.ENV_DATA_DIR] = str(self.staging)
        database_manager.refresh_storage_paths()
        uploader.refresh_upload_directory()
        main.dataset_registry = DatasetRegistry(self.staging / "databases" / "registry.db")
        main.dataset_registry.ensure_default_workspace()
        main.active_workspace_id = "default"
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        self.client = TestClient(main.app)
        from tests.auth_test_helper import make_admin_headers
        make_admin_headers(self.client)

    def tearDown(self):
        self.client.close()
        main.dataset_registry = self._orig_reg
        main.active_workspace_id = self._orig_ws
        main.qwen_client = self._orig_qwen
        database_manager.DATABASE_DIRECTORY = self._orig_db_dir
        database_manager.DATABASE_PATH = self._orig_db_path
        uploader.UPLOAD_DIRECTORY = self._orig_up_dir
        if self._orig_env is None:
            os.environ.pop(paths.ENV_DATA_DIR, None)
        else:
            os.environ[paths.ENV_DATA_DIR] = self._orig_env
        clear_schema_cache()
        self._tmp.cleanup()

    def _setup_ws_p4(self):
        self.client.post("/workspaces", json={"name": "P4", "workspace_id": "ws_p4"})
        ws = main.dataset_registry.get_workspace("ws_p4")
        dbp = Path(ws["database_path"])
        with closing(sqlite3.connect(dbp)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, customer_name TEXT, city TEXT, total_spent REAL)")
            conn.execute("CREATE TABLE products (product_id INTEGER PRIMARY KEY, product_name TEXT, price REAL)")
            conn.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id), order_date TEXT)")
            conn.execute("CREATE TABLE order_items (item_id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(order_id), product_id INTEGER REFERENCES products(product_id), qty INTEGER)")
            conn.executemany("INSERT INTO customers VALUES (?, ?, ?, ?)", [(1, "Ravi", "Vizag", 8000), (2, "Priya", "Hyderabad", 6500), (3, "Kiran", "Guntur", 2000)])
            conn.executemany("INSERT INTO products VALUES (?, ?, ?)", [(10, "Laptop", 65000), (11, "Mouse", 1200)])
            conn.executemany("INSERT INTO orders VALUES (?, ?, ?)", [(100, 1, "2026-02-01"), (101, 2, "2026-02-15")])
            conn.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?)", [(1, 100, 10, 1), (2, 101, 11, 2)])
            conn.commit()
        for t, r, c in [("customers", 3, 4), ("products", 2, 3), ("orders", 2, 3), ("order_items", 2, 4)]:
            main.dataset_registry.register_dataset("ws_p4", f"{t}.csv", "", "", "sqlite_test", t, r, c)

    def test_98_existing_single_table_pipeline(self):
        self._setup_ws_p4()
        main.qwen_client = _FakeLLM([
            "SELECT customer_name, city, total_spent FROM customers WHERE (city = 'Vizag' OR city = 'Hyderabad') AND total_spent > 5000"
        ])
        r1 = self.client.post("/query", json={
            "query": "Show customers from Vizag or Hyderabad who have total_spent more than 5000",
            "workspace_id": "ws_p4",
        }).json()
        self.assertTrue(r1["success"])
        self.assertEqual(r1["result"]["row_count"], 2)

    def test_99_existing_multi_table_join_pipeline(self):
        self._setup_ws_p4()
        main.qwen_client = _FakeLLM([
            "SELECT customers.customer_name, orders.order_date FROM customers JOIN orders ON customers.customer_id = orders.customer_id"
        ])
        r = self.client.post("/query", json={
            "query": "Show customer_name and order_date across customers and orders",
            "workspace_id": "ws_p4",
        }).json()
        self.assertTrue(r["success"])
        self.assertEqual(r["result"]["row_count"], 2)

    def test_100_multi_hop_join_with_aggregation(self):
        self._setup_ws_p4()
        main.qwen_client = _FakeLLM([
            "SELECT customers.customer_name, SUM(order_items.qty) AS total_qty "
            "FROM customers JOIN orders ON customers.customer_id = orders.customer_id "
            "JOIN order_items ON orders.order_id = order_items.order_id "
            "GROUP BY customers.customer_name"
        ])
        r2 = self.client.post("/query", json={
            "query": "Show total qty for each customer_name across customers and order_items",
            "workspace_id": "ws_p4",
        }).json()
        self.assertTrue(r2["success"])
        self.assertEqual(r2["query_plan"]["intermediate_tables"], ["orders"])

    def test_101_dataset_independent_schema_handling(self):
        sch_a = {"inventory_batches": {"columns": [{"name": "batch_code", "type": "TEXT", "sample_values": ["B1"]}, {"name": "unit_cost", "type": "REAL", "sample_values": [12.5]}], "foreign_keys": []}}
        plan = _build_plan("What is the average unit_cost?", sch_a)
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["function"], "AVG")
        self.assertEqual(plan["query_ir"]["aggregation"]["items"][0]["column"], "unit_cost")

    def test_102_prompt_budget_enforcement(self):
        big_schema = {
            f"table_{i}": {"columns": [{"name": f"col_{j}", "type": "TEXT", "sample_values": [f"v{j}"]} for j in range(15)], "foreign_keys": []}
            for i in range(15)
        }
        pb = PromptBuilder(raw_schema=big_schema, current_question="Show data", max_prompt_tokens=150)
        with self.assertRaises(PromptBudgetExceededError):
            pb.build_prompt()

    def test_103_bounded_sql_correction_on_consistency_failure(self):
        sch = _commerce_schema()
        plan = _build_plan("Show products priced between 1000 and 5000", sch)
        fake = _FakeLLM([
            "SELECT product_name, price FROM products WHERE price BETWEEN 1000 AND 5000"
        ])
        gate = SQLValidationGate(sch, query_plan=plan)
        corr = SQLCorrector(llm_client=fake, max_attempts=1, gate=gate)
        res = corr.correct(
            question="Show products priced between 1000 and 5000",
            plan=plan,
            schema=sch,
            sql="SELECT product_name, price FROM products WHERE price > 9000",
        )
        self.assertTrue(res["valid"])
        self.assertEqual(res["attempts"], 1)

    def test_104_read_only_execution(self):
        v = SQLValidator("DROP TABLE customers;", _commerce_schema())
        self.assertFalse(v.is_read_only())

    def test_105_result_metadata_classification_and_evaluator(self):
        # Single-row single-col NON-aggregate lookup must be "table", NOT "single_value"
        rp_lookup = ResultProcessor(
            {"success": True, "columns": ["customer_name"], "rows": [{"customer_name": "Ravi"}], "row_count": 1},
            generated_sql="SELECT customer_name FROM customers WHERE customer_id = 1",
        ).process()
        self.assertEqual(rp_lookup["result_type"], "table")

        # Scalar aggregate 1x1 must be "single_value"
        rp_agg = ResultProcessor(
            {"success": True, "columns": ["avg_price"], "rows": [{"avg_price": 3000.0}], "row_count": 1},
            generated_sql="SELECT AVG(price) AS avg_price FROM products",
        ).process()
        self.assertEqual(rp_agg["result_type"], "single_value")

        # NULL-only classified honestly
        rp_null = ResultProcessor(
            {"success": True, "columns": ["email"], "rows": [{"email": None}], "row_count": 1},
            generated_sql="SELECT email FROM customers WHERE customer_id = 99",
        ).process()
        self.assertEqual(rp_null["metadata"]["result_classification"], "null_only")

        # Ranking
        rp_rank = ResultProcessor(
            {"success": True, "columns": ["product_name", "price"], "rows": [{"product_name": "Laptop", "price": 65000}], "row_count": 1},
            generated_sql="SELECT product_name, price FROM products ORDER BY price DESC LIMIT 3",
        ).process()
        self.assertEqual(rp_rank["result_type"], "ranking")

        # Evaluator separation
        ev = QueryEvaluator()
        ev.add_record(EvaluationRecord(question="q1", mode="fakellm", sql_valid=True, execution_ok=True, execution_accurate=True, inference_s=0.01))
        ev.add_record(EvaluationRecord(question="q2", mode="live_qwen", sql_valid=True, execution_ok=True, execution_accurate=False, inference_s=12.5))
        self.assertEqual(ev.summarize("fakellm")["sql_generation"]["execution_accuracy"], 1.0)
        self.assertEqual(ev.summarize("live_qwen")["sql_generation"]["execution_accuracy"], 0.0)
