from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main
from database import database_manager
from database.query_executor import QueryExecutor, get_execution_semaphore
from database.schema_extractor import clear_schema_cache
from dataset import uploader
from intelligence.question_analyzer import QuestionAnalyzer
from intelligence.query_planner import QueryPlanner
from sql.execution_config import ExecutionSecurityConfig
from sql.sql_corrector import SQLCorrector
from sql.sql_parameterizer import parameterize_sql_literals
from sql.sql_validation_gate import SQLValidationGate
from sql.sql_validator import SQLValidator
from storage import paths
from storage.registry import DatasetRegistry


class _FakeLLM:
    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.model_name = "fake-qwen-p5"
        self.num_ctx = 4096
        self.last_stats = {"model": self.model_name, "elapsed_s": 0.01, "prompt_eval_count": 100, "eval_count": 20}

    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
        if not self.responses:
            raise RuntimeError("FakeLLM exhausted")
        return self.responses.pop(0)


def _commerce_schema() -> dict:
    return {
        "_workspace_id": "ws_sec",
        "customers": {
            "workspace_id": "ws_sec",
            "columns": [
                {"name": "customer_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2]},
                {"name": "customer_name", "type": "TEXT", "sample_values": ["Ravi", "Priya"]},
                {"name": "city", "type": "TEXT", "sample_values": ["Vizag", "Hyderabad"]},
                {"name": "total_spent", "type": "REAL", "sample_values": [8200.0, 6400.0]},
            ],
            "foreign_keys": [],
        },
        "orders": {
            "workspace_id": "ws_sec",
            "columns": [
                {"name": "order_id", "type": "INTEGER", "primary_key": True, "sample_values": [101, 102]},
                {"name": "customer_id", "type": "INTEGER", "sample_values": [1, 2]},
                {"name": "order_date", "type": "TEXT", "sample_values": ["2026-01-15", "2026-02-10"]},
                {"name": "order_value", "type": "REAL", "sample_values": [65000.0, 4500.0]},
            ],
            "foreign_keys": [{"column": ["customer_id"], "references_table": "customers", "references_column": ["customer_id"]}],
        },
    }


def _create_isolated_db(db_path: Path, with_view: bool = False) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, customer_name TEXT, city TEXT, total_spent REAL)"
        )
        conn.execute(
            "CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id), order_date TEXT, order_value REAL)"
        )
        conn.execute("CREATE TABLE hidden_secret (secret_id INTEGER PRIMARY KEY, token TEXT)")
        conn.executemany(
            "INSERT INTO customers VALUES (?, ?, ?, ?)",
            [
                (1, "Ravi", "Vizag", 8200.0),
                (2, "Priya", "Hyderabad", 6400.0),
                (3, None, "Vizag", 3100.0),
            ],
        )
        conn.executemany(
            "INSERT INTO orders VALUES (?, ?, ?, ?)",
            [
                (101, 1, "2026-01-15", 65000.0),
                (102, 2, "2026-02-10", 4500.0),
            ],
        )
        conn.execute("INSERT INTO hidden_secret VALUES (1, 'TOP_SECRET_VALUE')")
        if with_view:
            conn.execute("CREATE VIEW cust_view AS SELECT customer_name, city FROM customers")
            conn.execute("CREATE VIEW secret_view AS SELECT token FROM hidden_secret")
        conn.commit()


class GroupASQLStatementRestrictionTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()
        self.gate = SQLValidationGate(self.schema)

    def test_01_to_04_legitimate_read_only_queries_accepted(self):
        valid_queries = [
            "SELECT * FROM customers;",
            "SELECT c.customer_name, o.order_value FROM customers c JOIN orders o ON c.customer_id = o.customer_id;",
            "WITH cte AS (SELECT customer_id, SUM(order_value) AS tot FROM orders GROUP BY customer_id) SELECT cte.customer_id, cte.tot FROM cte WHERE cte.tot > 1000;",
            "SELECT customer_name FROM customers WHERE customer_id IN (SELECT customer_id FROM orders);",
        ]
        for sql in valid_queries:
            res = self.gate.validate(sql)
            self.assertTrue(res["valid"], f"Expected valid read-only SQL: {sql} -> {res}")

    def test_05_to_20_destructive_admin_multistatement_and_with_dml_rejected(self):
        malicious_queries = [
            ("DELETE", "DELETE FROM customers;"),
            ("UPDATE", "UPDATE customers SET city = 'X';"),
            ("INSERT", "INSERT INTO customers VALUES (99, 'X', 'Y', 1.0);"),
            ("DROP", "DROP TABLE customers;"),
            ("ALTER", "ALTER TABLE customers ADD COLUMN evil TEXT;"),
            ("CREATE", "CREATE TABLE test_tbl (id INTEGER);"),
            ("CREATE TEMP", "CREATE TEMP TABLE temp_tbl (id INTEGER);"),
            ("REPLACE", "REPLACE INTO customers VALUES (1, 'X', 'Y', 1.0);"),
            ("ATTACH", "ATTACH DATABASE 'other.db' AS aux;"),
            ("DETACH", "DETACH DATABASE aux;"),
            ("VACUUM", "VACUUM;"),
            ("PRAGMA", "PRAGMA writable_schema = ON;"),
            ("TRANSACTION", "BEGIN TRANSACTION;"),
            ("COMMIT", "COMMIT;"),
            ("MULTI_STMT", "SELECT * FROM customers; DROP TABLE customers;"),
            ("WITH_DELETE", "WITH target AS (SELECT customer_id FROM customers) DELETE FROM customers;"),
            ("COMMENT_HIDE", "SELECT * FROM customers; /* hidden comment */ DELETE FROM customers;"),
            ("LINE_COMMENT_HIDE", "SELECT * FROM customers; -- comment\nDROP TABLE customers;"),
            ("MALFORMED", "SELECT FROM WHERE ???;"),
            ("UNSAFE_FUNC", "SELECT load_extension('evil.dll') FROM customers;"),
        ]
        for label, sql in malicious_queries:
            res = self.gate.validate(sql)
            self.assertFalse(res["valid"], f"[{label}] Expected rejection for {sql!r}, got {res}")


class GroupBWorkspaceAndTableAuthorizationTests(unittest.TestCase):
    def test_21_to_26_table_internal_and_view_authorization(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ws_auth.db"
            _create_isolated_db(db_path, with_view=True)

            # 21. Approved table read accepted
            ex = QueryExecutor(db_path, allowed_tables=["customers", "orders"])
            ok = ex.execute("SELECT customer_name, city FROM customers WHERE city = 'Vizag'")
            self.assertTrue(ok["success"], ok)
            self.assertEqual(len(ok["rows"]), 2)

            # 22-23. Unapproved / cross-workspace table read rejected at AST & authorizer
            unauth = ex.execute("SELECT token FROM hidden_secret")
            self.assertFalse(unauth["success"])
            self.assertEqual(unauth["error_type"], "unauthorized_table")
            unauth_runtime = ex.execute("SELECT token FROM hidden_secret", enforce_ast=False)
            self.assertFalse(unauth_runtime["success"])
            self.assertEqual(unauth_runtime["error_type"], "unauthorized_table")

            # 24. SQLite internal tables rejected
            for tbl in ("sqlite_master", "sqlite_schema", "sqlite_temp_master"):
                r_ast = ex.execute(f"SELECT name FROM {tbl}")
                self.assertFalse(r_ast["success"])
                self.assertEqual(r_ast["error_type"], "internal_table_access")
                r_run = ex.execute(f"SELECT name FROM {tbl}", enforce_ast=False)
                self.assertFalse(r_run["success"])
                self.assertEqual(r_run["error_type"], "internal_table_access")

            # 25-26. Views blocked unless explicitly allowed & underlying table authorized
            r_view_ast = ex.execute("SELECT * FROM secret_view")
            self.assertFalse(r_view_ast["success"])
            r_view_run = ex.execute("SELECT * FROM cust_view", enforce_ast=False)
            self.assertFalse(r_view_run["success"])
            self.assertEqual(r_view_run["error_type"], "unauthorized_table")

            # Even if allow_views=True, secret_view's underlying table 'hidden_secret' is denied!
            cfg_views = ExecutionSecurityConfig(allow_views=True)
            ex_views = QueryExecutor(db_path, allowed_tables=["customers", "secret_view"], config=cfg_views)
            r_under = ex_views.execute("SELECT * FROM secret_view", enforce_ast=False)
            self.assertFalse(r_under["success"])
            self.assertEqual(r_under["error_type"], "unauthorized_table")

    def test_27_to_29_path_traversal_containment_and_registry_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            reg_dir = root / "databases"
            reg = DatasetRegistry(reg_dir / "registry.db")
            reg.ensure_default_workspace()

            # 27. Nonexistent DB rejected without creating empty file
            missing_db = reg_dir / "missing.db"
            res_missing = QueryExecutor(missing_db).execute("SELECT 1")
            self.assertFalse(res_missing["success"])
            self.assertEqual(res_missing["error_type"], "database_unavailable")
            self.assertFalse(missing_db.exists())

            # Unsupported extension rejected
            txt_path = root / "not_a_db.txt"
            txt_path.write_text("hi", encoding="utf-8")
            res_ext = QueryExecutor(txt_path).execute("SELECT 1")
            self.assertFalse(res_ext["success"])

            # 28. Workspace ID & path traversal rejected
            with self.assertRaises(ValueError):
                reg.create_workspace("BadWS", workspace_id="../../evil")
            with self.assertRaises(ValueError):
                reg.create_workspace("BadSlash", workspace_id="ws/evil")

            outside_db = root / "outside.db"
            _create_isolated_db(outside_db)
            res_outside = QueryExecutor(
                outside_db,
                enforce_path_containment=True,
                allowed_roots=[reg_dir],
                allowed_exact_paths=[],
            ).execute("SELECT * FROM customers")
            self.assertFalse(res_outside["success"])
            self.assertEqual(res_outside["error_type"], "unauthorized_workspace")

            # 29. Registry workspace isolation (cross-workspace DB path / table access blocked)
            ws_a = reg.create_workspace("WS A", workspace_id="ws_a")
            ws_b = reg.create_workspace("WS B", workspace_id="ws_b")
            self.assertNotEqual(ws_a["database_path"], ws_b["database_path"])
            with self.assertRaises(ValueError):
                paths.validate_workspace_database_path(
                    root / "databases" / "workspaces" / ".." / ".." / "outside.db",
                    allowed_roots=[reg_dir],
                )


class GroupCSQLiteAuthorizerAndFunctionsTests(unittest.TestCase):
    def test_30_to_43_runtime_authorizer_blocks_writes_and_dangerous_functions_preserves_safe_sql(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "auth.db"
            _create_isolated_db(db_path)
            ex = QueryExecutor(db_path, allowed_tables=["customers", "orders"])

            # 30-35. Bypass AST deliberately (enforce_ast=False) to prove SQLite authorizer + mode=ro + query_only block writes
            for sql in [
                "INSERT INTO customers VALUES (99, 'Bad', 'City', 0)",
                "DELETE FROM customers WHERE customer_id = 1",
                "UPDATE customers SET city = 'Hacked' WHERE customer_id = 1",
                "ATTACH DATABASE ':memory:' AS mem2",
                "DETACH DATABASE main",
                "PRAGMA writable_schema = ON",
                "DROP TABLE customers",
            ]:
                r = ex.execute(sql, enforce_ast=False)
                self.assertFalse(r["success"], f"Runtime authorizer should block {sql!r}: {r}")

            # 36-38. Blocked dangerous functions at AST & runtime authorizer layers
            for fn_sql in [
                "SELECT load_extension('evil')",
                "SELECT readfile('/etc/passwd')",
                "SELECT writefile('out.txt', 'abc')",
            ]:
                r_ast = ex.execute(fn_sql, enforce_ast=True)
                self.assertFalse(r_ast["success"])
                r_run = ex.execute(fn_sql, enforce_ast=False)
                self.assertFalse(r_run["success"])

            # Verify direct authorizer callback returns SQLITE_DENY on unsafe function and write ops
            state: dict = {}
            auth_cb = ex._build_authorizer(state=state)
            self.assertEqual(auth_cb(getattr(sqlite3, "SQLITE_INSERT", 18), "customers", None, "main", None), sqlite3.SQLITE_DENY)
            self.assertEqual(auth_cb(getattr(sqlite3, "SQLITE_FUNCTION", 31), None, "load_extension", None, None), sqlite3.SQLITE_DENY)
            self.assertEqual(auth_cb(getattr(sqlite3, "SQLITE_FUNCTION", 31), None, "readfile", None, None), sqlite3.SQLITE_DENY)
            self.assertEqual(auth_cb(getattr(sqlite3, "SQLITE_FUNCTION", 31), None, "writefile", None, None), sqlite3.SQLITE_DENY)
            self.assertEqual(auth_cb(getattr(sqlite3, "SQLITE_SELECT", 21), None, None, None, None), sqlite3.SQLITE_OK)

            # 39-43. Legitimate COUNT, SUM, AVG, MIN, MAX, and date functions remain functional
            r_agg = ex.execute(
                "SELECT COUNT(*) AS cnt, SUM(order_value) AS tot, AVG(order_value) AS avg_v, "
                "MIN(order_value) AS min_v, MAX(order_value) AS max_v, strftime('%Y-%m', MAX(order_date)) AS ym "
                "FROM orders"
            )
            self.assertTrue(r_agg["success"], r_agg)
            row = r_agg["rows"][0]
            self.assertEqual(row["cnt"], 2)
            self.assertEqual(row["ym"], "2026-02")


class GroupDExecutionTimeoutsTests(unittest.TestCase):
    def test_44_to_51_progress_handler_timeout_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "timeout.db"
            _create_isolated_db(db_path)

            # 44. Normal query completes quickly
            cfg_fast = ExecutionSecurityConfig(max_execution_time_s=0.05, progress_handler_steps=200)
            ex = QueryExecutor(db_path, timeout=0.05, allowed_tables=["customers", "orders"], config=cfg_fast)
            ok = ex.execute("SELECT customer_name FROM customers WHERE city = 'Vizag'")
            self.assertTrue(ok["success"], ok)

            # 45-47. Infinite / runaway recursive CTE interrupted cleanly inside deadline
            inf_cte = (
                "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt) "
                "SELECT COUNT(*) FROM cnt"
            )
            t0 = time.perf_counter()
            r_to = ex.execute(inf_cte)
            elapsed = time.perf_counter() - t0
            self.assertFalse(r_to["success"])
            self.assertEqual(r_to["error_type"], "execution_timeout")
            self.assertEqual(r_to["stage"], "database_execution")
            self.assertLess(elapsed, 2.0)

            # Also test expensive cartesian cross-join interruption
            with closing(sqlite3.connect(db_path)) as c:
                c.execute("CREATE TABLE big_nums (n INTEGER)")
                c.executemany("INSERT INTO big_nums VALUES (?)", [(i,) for i in range(400)])
                c.commit()
            ex_cart = QueryExecutor(db_path, timeout=0.03, allowed_tables=["big_nums"], config=cfg_fast)
            r_cart = ex_cart.execute("SELECT COUNT(*) FROM big_nums a, big_nums b, big_nums c")
            self.assertFalse(r_cart["success"])
            self.assertEqual(r_cart["error_type"], "execution_timeout")

            # 48-51. Handler removed, connection unlocked, subsequent safe query works cleanly
            ex_norm = QueryExecutor(db_path, timeout=2.0, allowed_tables=["customers"])
            r_after = ex_norm.execute("SELECT COUNT(*) AS c FROM customers")
            self.assertTrue(r_after["success"], r_after)
            self.assertEqual(r_after["rows"][0]["c"], 3)


class GroupERowColumnMemoryAndParameterizationTests(unittest.TestCase):
    def test_52_to_60_bounded_fetching_truncation_columns_nulls_and_parameterization(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "limits.db"
            with closing(sqlite3.connect(db_path)) as c:
                c.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT, amount REAL)")
                c.executemany(
                    "INSERT INTO items VALUES (?, ?, ?)",
                    [(i, None if i % 10 == 0 else f"item_{i}", float(i * 10)) for i in range(1, 2501)],
                )
                c.commit()

            # Exact boundary: 50 rows total in limit 50 -> truncated=False; limit 49 on 50 rows -> truncated=True
            ex_50 = QueryExecutor(db_path, max_rows=50, allowed_tables=["items"])
            r_exact = ex_50.execute("SELECT id, label, amount FROM items WHERE id <= 50 ORDER BY id ASC")
            self.assertTrue(r_exact["success"])
            self.assertEqual(r_exact["row_count"], 50)
            self.assertFalse(r_exact["truncated"])
            # NULL values and column names preserved
            self.assertEqual(r_exact["columns"], ["id", "label", "amount"])
            self.assertIsNone(r_exact["rows"][9]["label"])

            # 2500 rows with max_rows=50 fetched incrementally -> truncated=True, row_count=50
            r_trunc = ex_50.execute("SELECT id, label, amount FROM items ORDER BY id DESC")
            self.assertTrue(r_trunc["success"])
            self.assertEqual(r_trunc["row_count"], 50)
            self.assertTrue(r_trunc["truncated"])
            self.assertTrue(r_exact["parameterized"])

            # Aggregation calculates across ALL 2500 rows (NOT pre-truncated)
            r_agg = ex_50.execute("SELECT COUNT(*) AS cnt, SUM(amount) AS total FROM items")
            self.assertTrue(r_agg["success"])
            self.assertEqual(r_agg["rows"][0]["cnt"], 2500)

            # Column limit enforcement
            ex_col_cap = QueryExecutor(db_path, max_rows=10, max_columns=2, allowed_tables=["items"])
            r_cols = ex_col_cap.execute("SELECT id, label, amount FROM items")
            self.assertFalse(r_cols["success"])
            self.assertEqual(r_cols["error_type"], "resource_limit_exceeded")

            # 59. Existing ranking queries stay accurate within row bounds
            r_rank = ex_50.execute("SELECT id, amount FROM items ORDER BY amount DESC LIMIT 3")
            self.assertTrue(r_rank["success"])
            self.assertEqual([r["id"] for r in r_rank["rows"]], [2500, 2499, 2498])
            self.assertFalse(r_rank["truncated"])

            # Direct AST literal parameterization checks (Task H)
            p_sql, params = parameterize_sql_literals(
                "SELECT * FROM items WHERE (label = 'item_1' OR label = 'item_2') AND amount > -5.5"
            )
            self.assertIn(":p_0", p_sql)
            self.assertEqual(set(params.values()), {"item_1", "item_2", -5.5})


class GroupFSQLComplexityLimitsTests(unittest.TestCase):
    def setUp(self):
        self.schema = _commerce_schema()

    def test_61_to_69_complexity_limits_enforced_while_valid_queries_pass(self):
        # 61. Excessive length rejected
        cfg_len = ExecutionSecurityConfig(max_sql_length=60)
        res_len = SQLValidator("SELECT customer_name FROM customers WHERE city = 'Vizag' AND total_spent > 100", self.schema, cfg_len).validate_complexity()
        self.assertFalse(res_len["valid"])
        self.assertEqual(res_len["error_type"], "resource_limit_exceeded")

        # 62. Excessive AST nodes rejected
        cfg_ast = ExecutionSecurityConfig(max_ast_nodes=12)
        res_ast = SQLValidator("SELECT customer_id, customer_name, city, total_spent FROM customers WHERE city = 'Vizag' AND total_spent > 100", self.schema, cfg_ast).validate_complexity()
        self.assertFalse(res_ast["valid"])

        # 63. Excessive subquery nesting depth rejected
        cfg_depth = ExecutionSecurityConfig(max_subquery_depth=2)
        deep_sql = "SELECT * FROM customers WHERE customer_id IN (SELECT customer_id FROM orders WHERE customer_id IN (SELECT customer_id FROM customers))"
        res_depth = SQLValidator(deep_sql, self.schema, cfg_depth).validate_complexity()
        self.assertFalse(res_depth["valid"])

        # 64. Excessive JOIN count rejected
        cfg_join = ExecutionSecurityConfig(max_joins=1)
        join_sql = "SELECT c.customer_name FROM customers c JOIN orders o1 ON c.customer_id = o1.customer_id JOIN orders o2 ON c.customer_id = o2.customer_id"
        self.assertFalse(SQLValidator(join_sql, self.schema, cfg_join).validate_complexity()["valid"])

        # 65. Excessive CTE count rejected
        cfg_cte = ExecutionSecurityConfig(max_ctes=1)
        cte_sql = "WITH a AS (SELECT * FROM customers), b AS (SELECT * FROM orders) SELECT * FROM a"
        self.assertFalse(SQLValidator(cte_sql, self.schema, cfg_cte).validate_complexity()["valid"])

        # 66. Excessive subquery count rejected
        cfg_sub = ExecutionSecurityConfig(max_subqueries=1)
        two_subs = "SELECT * FROM customers WHERE customer_id IN (SELECT customer_id FROM orders) AND customer_id IN (SELECT customer_id FROM orders)"
        self.assertFalse(SQLValidator(two_subs, self.schema, cfg_sub).validate_complexity()["valid"])

        # 67. Excessive LIMIT rejected
        self.assertFalse(SQLValidator("SELECT * FROM customers LIMIT 50000", self.schema).validate_complexity()["valid"])

        # 68-69. Normal multi-hop JOIN & nested subquery accepted under defaults
        gate = SQLValidationGate(self.schema)
        self.assertTrue(gate.validate("SELECT c.customer_name, o.order_value FROM customers c JOIN orders o ON c.customer_id = o.customer_id")["valid"])
        self.assertTrue(gate.validate("SELECT customer_name FROM customers WHERE total_spent > (SELECT AVG(total_spent) FROM customers)")["valid"])


class GroupGSQLCorrectionSafetyTests(unittest.TestCase):
    def test_70_to_76_correction_loop_bounded_and_cannot_bypass_security_gates(self):
        schema = _commerce_schema()
        gate = SQLValidationGate(schema, approved_relationships=[])

        # 70. Valid corrected SQL passes full gate
        corr_ok = SQLCorrector(_FakeLLM(["SELECT customer_name FROM customers"]), max_attempts=1, gate=gate)
        res_ok = corr_ok.correct("Show customer names", {}, schema, "SELECT bad_col FROM customers")
        self.assertTrue(res_ok["valid"])
        self.assertEqual(res_ok["attempts"], 1)

        # 71-73. Corrected DML, cross-workspace unknown table, and unapproved JOIN all stay rejected
        for bad_repair in [
            "DROP TABLE customers;",
            "SELECT * FROM other_workspace_tbl;",
            "SELECT c.customer_name, o.order_value FROM customers c JOIN orders o ON c.customer_id = o.customer_id;",
        ]:
            corr_bad = SQLCorrector(_FakeLLM([bad_repair]), max_attempts=1, gate=gate)
            res_bad = corr_bad.correct("Show customer names", {}, schema, "SELECT bad_col FROM customers")
            self.assertFalse(res_bad["valid"], f"Correction must reject {bad_repair!r}")
            self.assertIsNone(res_bad["sql"])

        # 74. Corrected inconsistent SQL rejected by SQLPlanConsistencyValidator
        qa = QuestionAnalyzer(schema).analyze("Show customers from Vizag")
        plan = QueryPlanner(schema).build_plan(qa)
        gate_plan = SQLValidationGate(schema, approved_relationships=[], query_plan=plan)
        corr_incons = SQLCorrector(_FakeLLM(["SELECT customer_name FROM customers WHERE total_spent > 9999"]), max_attempts=1, gate=gate_plan)
        res_incons = corr_incons.correct("Show customers from Vizag", plan, schema, "SELECT bad_col FROM customers")
        self.assertFalse(res_incons["valid"])
        self.assertEqual(res_incons["validation"]["stage"], "consistency")

        # 75. Retry attempts strictly bounded (max 2)
        corr_bound = SQLCorrector(_FakeLLM(["SELECT x", "SELECT y", "SELECT customer_name FROM customers"]), max_attempts=10, gate=gate)
        self.assertEqual(corr_bound.max_attempts, 2)


class GroupHAPIConcurrencyAndDataIntegrityTests(unittest.TestCase):
    def setUp(self):
        clear_schema_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.staging = Path(self._tmp.name).resolve()
        self._orig_env = os.environ.get(paths.ENV_DATA_DIR)
        self._orig_reg = main.dataset_registry
        self._orig_ws = main.active_workspace_id
        self._orig_db = main.current_database_path
        self._orig_llm = main.qwen_client
        os.environ[paths.ENV_DATA_DIR] = str(self.staging)
        database_manager.refresh_storage_paths()
        uploader.refresh_upload_directory()
        self.reg = DatasetRegistry(self.staging / "databases" / "registry.db")
        self.reg.ensure_default_workspace()
        ws = self.reg.create_workspace("Phase5 API", workspace_id="ws_p5_api")
        self.db_path = Path(ws["database_path"])
        _create_isolated_db(self.db_path, with_view=True)
        for t, rc, cc in [("customers", 3, 4), ("orders", 2, 4)]:
            self.reg.register_dataset("ws_p5_api", f"{t}.csv", "", "", "sqlite_test", t, rc, cc)
        main.dataset_registry = self.reg
        main.active_workspace_id = "ws_p5_api"
        main.current_database_path = str(self.db_path)

    def tearDown(self):
        main.dataset_registry = self._orig_reg
        main.active_workspace_id = self._orig_ws
        main.current_database_path = self._orig_db
        main.qwen_client = self._orig_llm
        if self._orig_env is None:
            os.environ.pop(paths.ENV_DATA_DIR, None)
        else:
            os.environ[paths.ENV_DATA_DIR] = self._orig_env
        database_manager.refresh_storage_paths()
        uploader.refresh_upload_directory()
        clear_schema_cache()
        self._tmp.cleanup()

    def test_77_to_84_api_structured_errors_redaction_and_concurrency_semaphore(self):
        # 77 & 79. Structured validation failure without filesystem path leakage
        main.qwen_client = _FakeLLM(["DROP TABLE customers;", "DROP TABLE customers;"])
        with TestClient(main.app) as client:
            from tests.auth_test_helper import make_admin_headers
            make_admin_headers(client)
            r_val = client.post("/query", json={"query": "Show all customers", "workspace_id": "ws_p5_api"}).json()
            self.assertFalse(r_val["success"])
            self.assertEqual(r_val["error_category"], "sql_validation_failure")
            self.assertIn("error_type", r_val)
            self.assertIn("stage", r_val)
            self.assertIn("request_id", r_val)
            self.assertNotIn(str(self.staging), str(r_val))

        # 78. Structured API execution_timeout response without leaking path
        cfg_to = ExecutionSecurityConfig(max_execution_time_s=0.03, progress_handler_steps=100, allow_views=False)
        main.qwen_client = _FakeLLM([
            "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt) SELECT cnt.x FROM cnt WHERE cnt.x < 0;"
        ])
        with patch("main.get_execution_config", return_value=cfg_to):
            with TestClient(main.app) as client:
                from tests.auth_test_helper import make_admin_headers
                make_admin_headers(client)
                r_to = client.post("/query", json={"query": "Show all customers", "workspace_id": "ws_p5_api"}).json()
                self.assertFalse(r_to["success"])
                self.assertEqual(r_to["error_category"], "execution_timeout")
                self.assertEqual(r_to["error_type"], "execution_timeout")
                self.assertEqual(r_to["stage"], "database_execution")
                self.assertNotIn(str(self.staging), str(r_to))

        # 80-84. Semaphore limit enforced & released deterministically across concurrent reads
        sem = threading.BoundedSemaphore(1)
        sem.acquire()
        cfg_sem = ExecutionSecurityConfig(concurrency_acquire_timeout_s=0.05)
        ex_busy = QueryExecutor(self.db_path, allowed_tables=["customers"], config=cfg_sem, execution_semaphore=sem)
        r_busy = ex_busy.execute("SELECT * FROM customers")
        self.assertFalse(r_busy["success"])
        self.assertEqual(r_busy["error_type"], "concurrency_limit_exceeded")
        sem.release()

        # Semaphore released after both success and error, allowing concurrent reads
        ex_pool = QueryExecutor(self.db_path, allowed_tables=["customers"], execution_semaphore=get_execution_semaphore(4))
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: ex_pool.execute("SELECT customer_name FROM customers"), range(8)))
        self.assertTrue(all(r["success"] for r in results))

    def test_85_to_90_staging_integrity_preserved_after_malicious_queries(self):
        before_sha = hashlib.sha256(self.db_path.read_bytes()).hexdigest()
        with closing(sqlite3.connect(self.db_path)) as c:
            before_counts = {
                "customers": c.execute("SELECT COUNT(*) FROM customers").fetchone()[0],
                "orders": c.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
                "hidden_secret": c.execute("SELECT COUNT(*) FROM hidden_secret").fetchone()[0],
            }

        ex = QueryExecutor(self.db_path, allowed_tables=["customers", "orders"])
        for attack in [
            "DROP TABLE customers;",
            "DELETE FROM customers;",
            "UPDATE customers SET total_spent = 0;",
            "INSERT INTO customers VALUES (50, 'X', 'Y', 1);",
            "SELECT * FROM hidden_secret;",
            "SELECT * FROM sqlite_master;",
            "SELECT load_extension('x');",
            "SELECT * FROM customers; DROP TABLE orders;",
        ]:
            res = ex.execute(attack)
            self.assertFalse(res["success"])

        after_sha = hashlib.sha256(self.db_path.read_bytes()).hexdigest()
        with closing(sqlite3.connect(self.db_path)) as c:
            after_counts = {
                "customers": c.execute("SELECT COUNT(*) FROM customers").fetchone()[0],
                "orders": c.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
                "hidden_secret": c.execute("SELECT COUNT(*) FROM hidden_secret").fetchone()[0],
            }
        self.assertEqual(before_sha, after_sha)
        self.assertEqual(before_counts, after_counts)


if __name__ == "__main__":
    unittest.main()
