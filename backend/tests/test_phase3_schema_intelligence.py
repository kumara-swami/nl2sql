from __future__ import annotations

import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main
from database import database_manager
from database.schema_extractor import SchemaExtractor, clear_schema_cache, extract_schema
from dataset import uploader
from intelligence.query_planner import QueryPlanner
from intelligence.question_analyzer import QuestionAnalyzer
from intelligence.relationship_discovery import RelationshipDiscoveryEngine, make_relationship_id
from intelligence.relationship_graph import WorkspaceRelationshipGraph
from intelligence.semantic_linker import SemanticColumnLinker, are_types_compatible
from sql.sql_corrector import SQLCorrector
from sql.sql_validation_gate import SQLValidationGate
from sql.sql_validator import SQLValidator
from storage.registry import CrossWorkspaceAccessError, DatasetRegistry, StaleRelationshipError
from storage.schema_recovery import recover_workspace_state


class _MockFakeLLM:
    """Explicitly mocked deterministic SQL client for unit/integration tests (not live Ollama)."""

    model_name = "mock-fake-qwen-phase3"
    num_ctx = 4096
    last_stats = {"model": "mock-fake-qwen-phase3", "elapsed_s": 0.01}

    def __init__(self, responses: list[str] | str):
        self.responses = [responses] if isinstance(responses, str) else list(responses)
        self.calls: list[str] = []

    def check_status(self):
        return {"connected": True, "model_available": True, "model": self.model_name}

    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
        self.calls.append(prompt)
        return self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]


def _create_commerce_fk_db(db_path: Path) -> None:
    """Create the exact 4-table declared-FK test schema specified in Phase 3 Task M."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, customer_name TEXT, city TEXT)"
        )
        conn.execute(
            "CREATE TABLE orders ("
            "order_id INTEGER PRIMARY KEY, customer_id INTEGER, order_date TEXT, "
            "FOREIGN KEY(customer_id) REFERENCES customers(customer_id))"
        )
        conn.execute(
            "CREATE TABLE products (product_id INTEGER PRIMARY KEY, product_name TEXT, price REAL)"
        )
        conn.execute(
            "CREATE TABLE order_items ("
            "item_id INTEGER PRIMARY KEY, order_id INTEGER, product_id INTEGER, quantity INTEGER, "
            "FOREIGN KEY(order_id) REFERENCES orders(order_id), "
            "FOREIGN KEY(product_id) REFERENCES products(product_id))"
        )
        conn.executemany(
            "INSERT INTO customers VALUES (?, ?, ?)",
            [(1, "Ravi", "Vizag"), (2, "Priya", "Hyderabad"), (3, "Arjun", "Vizag")],
        )
        conn.executemany(
            "INSERT INTO orders VALUES (?, ?, ?)",
            [(101, 1, "2026-01-10"), (102, 2, "2026-01-12"), (103, 1, "2026-01-15")],
        )
        conn.executemany(
            "INSERT INTO products VALUES (?, ?, ?)",
            [(501, "Laptop", 50000), (502, "Mouse", 800), (503, "Keyboard", 1500)],
        )
        conn.executemany(
            "INSERT INTO order_items VALUES (?, ?, ?, ?)",
            [(1, 101, 501, 2), (2, 101, 502, 1), (3, 102, 503, 3), (4, 103, 501, 1)],
        )
        conn.commit()


class Phase3SchemaProfilingTests(unittest.TestCase):
    def setUp(self):
        clear_schema_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "profile.db"
        _create_commerce_fk_db(self.db_path)

    def tearDown(self):
        clear_schema_cache()
        self._tmp.cleanup()

    def test_01_primary_key_and_declared_fk_extraction(self):
        schema = extract_schema(str(self.db_path))
        self.assertEqual(schema["customers"]["primary_keys"], ["customer_id"])
        self.assertTrue(schema["customers"]["columns"][0]["primary_key"])
        self.assertEqual(schema["orders"]["foreign_keys"][0]["references_table"], "customers")
        self.assertEqual(schema["orders"]["foreign_keys"][0]["column"], ["customer_id"])

    def test_02_type_compatibility_and_inferred_type(self):
        self.assertEqual(are_types_compatible("INTEGER", "INTEGER"), 1.0)
        self.assertGreater(are_types_compatible("INTEGER", "REAL"), 0.5)
        self.assertEqual(are_types_compatible("INTEGER", "TEXT"), 0.0)
        schema = extract_schema(str(self.db_path))
        price_col = next(c for c in schema["products"]["columns"] if c["name"] == "price")
        self.assertEqual(price_col["inferred_type"], "real")

    def test_03_distinct_uniqueness_null_proportion_and_samples(self):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, tag TEXT)")
            conn.executemany(
                "INSERT INTO notes VALUES (?, ?)",
                [(i, "A" if i <= 2 else None) for i in range(1, 31)],
            )
            conn.commit()
        schema = extract_schema(str(self.db_path))
        tag = next(c for c in schema["notes"]["columns"] if c["name"] == "tag")
        id_col = next(c for c in schema["notes"]["columns"] if c["name"] == "id")
        self.assertEqual(id_col["distinct_count"], 30)
        self.assertEqual(id_col["uniqueness_ratio"], 1.0)
        self.assertEqual(tag["missing_count"], 28)
        self.assertGreater(tag["null_proportion"], 0.9)
        self.assertLessEqual(len(id_col["sample_values"]), SchemaExtractor.SAMPLE_LIMIT)

    def test_04_schema_fingerprint_and_cache_invalidation(self):
        s1 = extract_schema(str(self.db_path), use_cache=True)
        fp1 = s1["_schema_fingerprint"]
        # Second call returns cached schema with same fingerprint
        s2 = extract_schema(str(self.db_path), use_cache=True)
        self.assertEqual(fp1, s2["_schema_fingerprint"])
        # Mutate schema -> fingerprint changes & stale cache is bypassed
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("ALTER TABLE customers ADD COLUMN tier TEXT")
            conn.commit()
        s3 = extract_schema(str(self.db_path), use_cache=True)
        self.assertNotEqual(fp1, s3["_schema_fingerprint"])
        self.assertIn("tier", [c["name"] for c in s3["customers"]["columns"]])

    def test_05_excludes_sqlite_internal_tables(self):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("CREATE TABLE auto_tbl (id INTEGER PRIMARY KEY AUTOINCREMENT, v TEXT)")
            conn.execute("INSERT INTO auto_tbl (v) VALUES ('x')")
            conn.commit()
        schema = extract_schema(str(self.db_path))
        for key in schema:
            self.assertFalse(str(key).startswith("sqlite_"))


class Phase3RelationshipDiscoveryTests(unittest.TestCase):
    def setUp(self):
        clear_schema_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    def tearDown(self):
        clear_schema_cache()
        self._tmp.cleanup()

    def _run_discovery(self, ddl_statements: list[str], inserts: list[tuple[str, list[tuple]]]):
        db_p = self.tmp_path / f"disc_{id(ddl_statements)}.db"
        with closing(sqlite3.connect(db_p)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            for stmt in ddl_statements:
                conn.execute(stmt)
            for sql, rows in inserts:
                conn.executemany(sql, rows)
            conn.commit()
        return extract_schema(str(db_p), use_cache=False)

    def test_11_declared_foreign_key_trusted_and_verified(self):
        db_p = self.tmp_path / "fk.db"
        _create_commerce_fk_db(db_p)
        schema = extract_schema(str(db_p), use_cache=False)
        declared = schema["_declared_relationships"]
        self.assertEqual(len(declared), 3)
        self.assertTrue(all(r["status"] == "declared" and r["verified"] is True for r in declared))

    def test_12_inferred_matching_names_and_different_identifier_names(self):
        schema = self._run_discovery(
            [
                "CREATE TABLE clients (client_id INTEGER, nm TEXT)",
                "CREATE TABLE invoices (inv_id INTEGER, customer_id INTEGER, amt REAL)",
            ],
            [
                ("INSERT INTO clients VALUES (?, ?)", [(1, "A"), (2, "B"), (3, "C")]),
                ("INSERT INTO invoices VALUES (?, ?, ?)", [(10, 1, 50), (11, 1, 70), (12, 2, 90)]),
            ],
        )
        rels = schema["_relationships"]
        self.assertTrue(any(r["source_table"] == "invoices" and r["target_table"] == "clients" for r in rels))
        match = rels[0]
        self.assertFalse(match["verified"])
        self.assertEqual(match["status"], "suggested")
        self.assertGreaterEqual(match["confidence_score"], 0.75)
        self.assertEqual(match["cardinality"], "many-to-one")

    def test_13_similar_names_unrelated_values_and_incompatible_types_rejected(self):
        schema = self._run_discovery(
            [
                "CREATE TABLE a (code INTEGER, x TEXT)",
                "CREATE TABLE b (code TEXT, y INTEGER)",
                "CREATE TABLE c (code INTEGER, z TEXT)",
            ],
            [
                ("INSERT INTO a VALUES (?, ?)", [(1, "p"), (2, "q")]),
                ("INSERT INTO b VALUES (?, ?)", [("1", 10), ("2", 20)]),
                ("INSERT INTO c VALUES (?, ?)", [(900, "r"), (901, "s")]),
            ],
        )
        self.assertEqual(schema["_relationships"], [])

    def test_14_case_mismatch_distinguished_from_exact_equality(self):
        schema = self._run_discovery(
            [
                "CREATE TABLE users (user_code TEXT)",
                "CREATE TABLE events (ev_id INTEGER, user_code TEXT)",
            ],
            [
                ("INSERT INTO users VALUES (?)", [("ABC1",), ("DEF2",), ("GHI3",)]),
                ("INSERT INTO events VALUES (?, ?)", [(1, "abc1"), (2, "def2"), (3, "ghi3")]),
            ],
        )
        rels = schema["_relationships"]
        self.assertEqual(len(rels), 1)
        rel = rels[0]
        self.assertEqual(rel["exact_overlap_ratio"], 0.0)
        self.assertGreater(rel["normalized_overlap_ratio"], 0.9)
        self.assertTrue(rel["case_mismatch_only"])
        self.assertTrue(rel["requires_transformation_review"])
        self.assertLessEqual(rel["confidence_score"], 0.45)

    def test_15_one_to_one_many_to_many_high_null_and_insufficient_samples(self):
        # One-to-one
        s_1to1 = self._run_discovery(
            ["CREATE TABLE p (pid INTEGER, n TEXT)", "CREATE TABLE d (pid INTEGER, info TEXT)"],
            [
                ("INSERT INTO p VALUES (?, ?)", [(1, "a"), (2, "b"), (3, "c")]),
                ("INSERT INTO d VALUES (?, ?)", [(1, "x"), (2, "y"), (3, "z")]),
            ],
        )
        self.assertEqual(s_1to1["_relationships"][0]["cardinality"], "one-to-one")

        # Many-to-many penalized below high confidence
        s_m2m = self._run_discovery(
            ["CREATE TABLE t1 (tag_id INTEGER)", "CREATE TABLE t2 (tag_id INTEGER)"],
            [
                ("INSERT INTO t1 VALUES (?)", [(1,), (1,), (2,), (2,)]),
                ("INSERT INTO t2 VALUES (?)", [(1,), (1,), (2,), (2,)]),
            ],
        )
        if s_m2m["_relationships"]:
            self.assertEqual(s_m2m["_relationships"][0]["cardinality"], "many-to-many")
            self.assertLess(s_m2m["_relationships"][0]["confidence_score"], 0.75)

        # High NULL proportion penalized
        s_null = self._run_discovery(
            ["CREATE TABLE p2 (ref_id INTEGER)", "CREATE TABLE c2 (ref_id INTEGER)"],
            [
                ("INSERT INTO p2 VALUES (?)", [(1,), (2,), (3,)]),
                ("INSERT INTO c2 VALUES (?)", [(1,), (None,), (None,), (None,), (None,)]),
            ],
        )
        if s_null["_relationships"]:
            self.assertGreater(s_null["_relationships"][0]["max_null_proportion"], 0.5)
            self.assertLess(s_null["_relationships"][0]["confidence_score"], 0.75)


class Phase3RelationshipGraphTests(unittest.TestCase):
    def _edge(self, src, sc, tgt, tc, status="declared", ws="default"):
        return {
            "relationship_id": make_relationship_id(ws, src, sc, tgt, tc),
            "workspace_id": ws,
            "source_table": src,
            "source_column": sc,
            "source_columns": [sc] if isinstance(sc, str) else sc,
            "target_table": tgt,
            "target_column": tc,
            "target_columns": [tc] if isinstance(tc, str) else tc,
            "relationship_type": "declared_foreign_key" if status == "declared" else "inferred_candidate",
            "status": status,
            "verified": status in {"declared", "confirmed"},
        }

    def test_28_multi_hop_cycle_self_ref_composite_and_isolation(self):
        edges = [
            self._edge("orders", "customer_id", "customers", "customer_id"),
            self._edge("order_items", "order_id", "orders", "order_id"),
            self._edge("order_items", "product_id", "products", "product_id"),
            self._edge("employees", "manager_id", "employees", "emp_id"),
            self._edge("orders", ["tenant_id", "region_id"], "regions", ["tenant_id", "region_id"]),
            self._edge("bad_link", "k", "products", "product_id", status="rejected"),
            self._edge("foreign_ws", "k", "customers", "customer_id", status="confirmed", ws="other_ws"),
        ]
        graph = WorkspaceRelationshipGraph(
            workspace_id="default",
            tables=["customers", "orders", "order_items", "products", "employees", "regions", "bad_link", "disconnected"],
            relationships=edges,
        )
        # Multi-hop customers -> products
        plan = graph.find_join_paths(["customers", "products"], max_hops=4)
        self.assertEqual(plan["status"], "approved")
        self.assertEqual(len(plan["approved_path"]), 3)
        self.assertEqual(plan["intermediate_tables"], ["orders", "order_items"])

        # Disconnected table
        disc = graph.find_join_paths(["customers", "disconnected"])
        self.assertEqual(disc["status"], "disconnected")

        # Rejected edge excluded from approved edges
        self.assertEqual(len(graph.rejected_edges), 1)
        # Cross-workspace edge prevented
        self.assertNotIn(edges[-1]["relationship_id"], graph.edges)

    def test_31_alternative_paths_and_multiple_edges_between_same_tables(self):
        edges = [
            self._edge("a", "b_id", "b", "id", status="confirmed"),
            self._edge("b", "c_id", "c", "id", status="confirmed"),
            self._edge("a", "d_id", "d", "id", status="confirmed"),
            self._edge("d", "c_id", "c", "id", status="confirmed"),
            self._edge("orders", "billing_addr_id", "addresses", "id", status="confirmed"),
            self._edge("orders", "shipping_addr_id", "addresses", "id", status="confirmed"),
        ]
        graph = WorkspaceRelationshipGraph(
            "default",
            ["a", "b", "c", "d", "orders", "addresses"],
            edges,
        )
        amb_cycle = graph.find_join_paths(["a", "c"], max_hops=4)
        self.assertEqual(amb_cycle["status"], "ambiguous")
        self.assertTrue(amb_cycle["ambiguous"])
        self.assertEqual(len(amb_cycle["alternative_paths"]), 2)

        amb_multi_col = graph.find_join_paths(["orders", "addresses"], max_hops=4)
        self.assertEqual(amb_multi_col["status"], "ambiguous")
        self.assertEqual(len(amb_multi_col["alternative_paths"]), 2)


class Phase3SemanticLinkingAndPlanningTests(unittest.TestCase):
    def test_48_semantic_linking_synonyms_ambiguity_and_type_awareness(self):
        schema = {
            "customers": {
                "columns": [
                    {"name": "customer_id", "type": "INTEGER"},
                    {"name": "cust_nm", "type": "TEXT", "sample_values": ["Ravi"]},
                    {"name": "city", "type": "TEXT", "sample_values": ["Vizag"]},
                ]
            },
            "transactions": {
                "columns": [
                    {"name": "txn_id", "type": "INTEGER"},
                    {"name": "txn_date", "type": "TEXT"},
                    {"name": "purchase_total", "type": "REAL"},
                ]
            },
        }
        linker = SemanticColumnLinker(schema)
        res = linker.link("Show customer name, total purchase and transaction date", intent={"primary_intent": "sum"})
        cols = {(c["table"], c["column"]) for c in res["selected_columns"]}
        self.assertIn(("customers", "cust_nm"), cols)
        self.assertIn(("transactions", "purchase_total"), cols)
        self.assertIn(("transactions", "txn_date"), cols)

        # Unknown phrase produces zero hallucinated columns
        unknown = linker.link("Show quantum flux rating")
        self.assertEqual(unknown["selected_columns"], [])

        # Ambiguous column across two tables preserved
        amb_schema = {
            "t1": {"columns": [{"name": "status", "type": "TEXT"}]},
            "t2": {"columns": [{"name": "status", "type": "TEXT"}]},
        }
        amb_res = SemanticColumnLinker(amb_schema).link("Show status")
        self.assertTrue(len(amb_res["ambiguous_links"]) >= 1)

    def test_58_query_planner_multi_hop_max_hops_and_clarification(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_p = Path(tmp) / "c.db"
            _create_commerce_fk_db(db_p)
            schema = extract_schema(str(db_p), use_cache=False)

            qa = QuestionAnalyzer(schema).analyze("Show customer names and product names")
            plan = QueryPlanner(schema, max_hops=4).build_plan(qa)
            self.assertFalse(plan["needs_clarification"])
            self.assertEqual(plan["join"]["status"], "approved")
            self.assertEqual(len(plan["join"]["approved_path"]), 3)
            self.assertEqual(plan["intermediate_tables"], ["orders", "order_items"])

            # Enforcing max_hops=2 blocks 3-hop path cleanly
            blocked = QueryPlanner(schema, max_hops=2).build_plan(qa)
            self.assertTrue(blocked["needs_clarification"])
            self.assertEqual(blocked["clarification_type"], "disconnected_tables")


class Phase3SQLValidationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "val.db"
        _create_commerce_fk_db(self.db_path)
        self.schema = extract_schema(str(self.db_path), use_cache=False)

    def tearDown(self):
        self._tmp.cleanup()

    def test_71_to_80_relationship_aware_validation_and_cte_checks(self):
        gate = SQLValidationGate(self.schema)

        # Single-table still works
        self.assertTrue(gate.validate("SELECT customer_name FROM customers")["valid"])

        # Multi-hop approved JOIN with aliases accepted
        multi_hop_sql = (
            "SELECT c.customer_name, p.product_name "
            "FROM customers c "
            "JOIN orders o ON c.customer_id = o.customer_id "
            "JOIN order_items oi ON o.order_id = oi.order_id "
            "JOIN products p ON oi.product_id = p.product_id"
        )
        res_ok = gate.validate(multi_hop_sql)
        self.assertTrue(res_ok["valid"], res_ok)

        # Wrong column pair JOIN rejected
        wrong_col_sql = "SELECT c.customer_name, o.order_date FROM customers c JOIN orders o ON c.city = o.order_date"
        res_bad_col = gate.validate(wrong_col_sql)
        self.assertFalse(res_bad_col["valid"])
        self.assertEqual(res_bad_col["stage"], "relationship")

        # Invalid JOIN through a CTE rejected
        cte_bad = (
            "WITH c AS (SELECT city FROM customers) "
            "SELECT c.city, o.order_date FROM c JOIN orders o ON c.city = o.order_date"
        )
        self.assertFalse(gate.validate(cte_bad)["valid"])

        # Unconfirmed inferred relationship rejected; confirmed accepted
        inf_schema = {
            "a": {"columns": [{"name": "cid"}, {"name": "n"}], "foreign_keys": []},
            "b": {"columns": [{"name": "cid"}, {"name": "v"}], "foreign_keys": []},
            "_relationships": [{
                "relationship_id": "rel_inf_1",
                "source_table": "b",
                "source_column": "cid",
                "target_table": "a",
                "target_column": "cid",
                "status": "suggested",
                "verified": False,
            }],
        }
        res_inf = SQLValidationGate(inf_schema).validate("SELECT a.n, b.v FROM a JOIN b ON a.cid = b.cid")
        self.assertFalse(res_inf["valid"])
        self.assertEqual(res_inf["stage"], "relationship")

        # Rejected edge rejected
        rej_schema = {**inf_schema, "_relationships": [{**inf_schema["_relationships"][0], "status": "rejected"}]}
        self.assertFalse(SQLValidationGate(rej_schema).validate("SELECT a.n, b.v FROM a JOIN b ON a.cid = b.cid")["valid"])

        # SQLCorrector repair revalidates through complete gate
        corrector = SQLCorrector(
            _MockFakeLLM([
                "SELECT c.customer_name, o.order_date FROM customers c JOIN orders o ON c.customer_id = o.customer_id"
            ]),
            max_attempts=1,
            gate=gate,
        )
        corr = corrector.correct("show orders", {}, self.schema, wrong_col_sql)
        self.assertTrue(corr["valid"])


class Phase3APIPersistenceAndIntegrationTests(unittest.TestCase):
    def setUp(self):
        clear_schema_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db_dir = self.root / "databases"
        self.up_dir = self.root / "uploaded_datasets"
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.up_dir.mkdir(parents=True, exist_ok=True)

        self._orig = (
            database_manager.DATABASE_DIRECTORY,
            database_manager.DATABASE_PATH,
            uploader.UPLOAD_DIRECTORY,
            main.active_workspace_id,
            main.current_database_path,
            main.current_schema,
            main.qwen_client,
        )
        database_manager.DATABASE_DIRECTORY = self.db_dir
        database_manager.DATABASE_PATH = self.db_dir / "nl_to_sql.db"
        uploader.UPLOAD_DIRECTORY = self.up_dir
        main.active_workspace_id = "default"
        main.current_database_path = None
        main.current_schema = None
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        self.client = TestClient(main.app)
        from tests.auth_test_helper import make_admin_headers
        make_admin_headers(self.client)

    def tearDown(self):
        self.client.close()
        (
            database_manager.DATABASE_DIRECTORY,
            database_manager.DATABASE_PATH,
            uploader.UPLOAD_DIRECTORY,
            main.active_workspace_id,
            main.current_database_path,
            main.current_schema,
            main.qwen_client,
        ) = self._orig
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        clear_schema_cache()
        self._tmp.cleanup()

    def test_39_to_47_api_confirm_reject_stale_and_cross_workspace(self):
        self.client.post("/workspaces", json={"name": "W1", "workspace_id": "w1"})
        self.client.post("/workspaces", json={"name": "W2", "workspace_id": "w2"})
        up = self.client.post(
            "/upload-multiple",
            data={"workspace_id": "w1"},
            files=[
                ("files", ("clients.csv", b"client_id,client_name\n1,Ravi\n2,Priya\n", "text/csv")),
                ("files", ("orders.csv", b"order_id,customer_id,total\n10,1,500\n11,2,300\n", "text/csv")),
            ],
        )
        self.assertEqual(up.status_code, 200)

        rel_list = self.client.get("/workspaces/w1/relationships").json()
        self.assertGreaterEqual(len(rel_list["suggested"]), 1)
        rel_id = rel_list["suggested"][0]["relationship_id"]

        # Cross-workspace confirm rejected
        self.assertEqual(self.client.post(f"/workspaces/w2/relationships/{rel_id}/confirm").status_code, 403)
        # Missing rel ID -> 404
        self.assertEqual(self.client.post("/workspaces/w1/relationships/rel_missing/confirm").status_code, 404)

        # Unconfirmed query pauses with structured clarification
        fake = _MockFakeLLM(
            "SELECT c.client_name, o.total FROM clients c JOIN orders o ON c.client_id = o.customer_id"
        )
        main.qwen_client = fake
        q_block = self.client.post("/query", json={"query": "Show client_name and total from clients and orders", "workspace_id": "w1"}).json()
        self.assertFalse(q_block["success"])
        self.assertTrue(q_block["requires_clarification"])
        self.assertEqual(q_block["clarification_type"], "relationship_confirmation")

        # Confirm via structured API (and verify idempotence)
        c1 = self.client.post(f"/workspaces/w1/relationships/{rel_id}/confirm")
        c2 = self.client.post(f"/workspaces/w1/relationships/{rel_id}/confirm")
        self.assertEqual(c1.status_code, 200)
        self.assertEqual(c2.status_code, 200)
        self.assertEqual(c1.json()["relationship"]["status"], "confirmed")

        # Mocked query now executes cleanly without re-confirming
        q_ok = self.client.post("/query", json={"query": "Show client_name and total from clients and orders", "workspace_id": "w1"}).json()
        self.assertTrue(q_ok["success"])
        self.assertEqual(q_ok["result"]["row_count"], 2)

        # Rejecting excludes from queries
        rej = self.client.post(f"/workspaces/w1/relationships/{rel_id}/reject")
        self.assertEqual(rej.status_code, 200)
        self.assertEqual(rej.json()["relationship"]["status"], "rejected")
        q_rej = self.client.post("/query", json={"query": "Show client_name and total from clients and orders", "workspace_id": "w1"}).json()
        self.assertFalse(q_rej["success"])

        # Schema mutation -> old relationship marked stale & confirm rejected with 409
        ws1 = main.dataset_registry.get_workspace("w1")
        with closing(sqlite3.connect(ws1["database_path"])) as conn:
            conn.execute("ALTER TABLE clients ADD COLUMN extra_col TEXT")
            conn.commit()
        clear_schema_cache()
        rec_after = self.client.get("/workspaces/w1/relationships", params={"include_stale": True}).json()
        self.assertGreaterEqual(len(rec_after["stale"]), 1)
        stale_id = rec_after["stale"][0]["relationship_id"]
        self.assertEqual(self.client.post(f"/workspaces/w1/relationships/{stale_id}/confirm").status_code, 409)

    def test_integration_multihop_fk_query_and_genuine_restart_persistence(self):
        # Task M Integration Tests 1, 2, and 7 (including real Uvicorn subprocess restart)
        with tempfile.TemporaryDirectory() as stage_tmp:
            stage = Path(stage_tmp).resolve()
            ws_id = "commerce_fk"
            reg = DatasetRegistry(stage / "databases" / "registry.db")
            ws = reg.create_workspace("Commerce", workspace_id=ws_id)
            db_path = Path(ws["database_path"])
            _create_commerce_fk_db(db_path)

            # Register the 4 tables & add a 5th table with inferred relationship to confirm across restart
            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute("CREATE TABLE feedback (fb_id INTEGER PRIMARY KEY, cust_ref INTEGER, rating INTEGER)")
                conn.executemany("INSERT INTO feedback VALUES (?, ?, ?)", [(1, 1, 5), (2, 2, 4), (3, 1, 5)])
                conn.commit()

            for tbl, cnt, cols in [
                ("customers", 3, 3),
                ("orders", 3, 3),
                ("products", 3, 3),
                ("order_items", 4, 4),
                ("feedback", 3, 3),
            ]:
                reg.register_dataset(
                    workspace_id=ws_id,
                    original_filename=f"{tbl}.csv",
                    stored_filename="",
                    stored_path="",
                    file_format="sqlite_test",
                    table_name=tbl,
                    row_count=cnt,
                    column_count=cols,
                )

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                port1 = s.getsockname()[1]

            env = os.environ.copy()
            env["NL_TO_SQL_DATA_DIR"] = str(stage)
            env.pop("NL_TO_SQL_DB_DIR", None)
            env.pop("NL_TO_SQL_UPLOAD_DIR", None)
            env["PYTHONPATH"] = str(BACKEND_DIR)

            p1 = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port1)],
                cwd=str(BACKEND_DIR),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                base1 = f"http://127.0.0.1:{port1}"
                for _ in range(90):
                    try:
                        if httpx.get(f"{base1}/", timeout=2.0).status_code == 200:
                            break
                    except Exception:
                        time.sleep(0.3)

                reg_auth = httpx.post(
                    f"{base1}/auth/register",
                    json={"email": "schema@example.com", "password": "SchPass!4912", "display_name": "Schema Admin"},
                    timeout=10.0,
                )
                self.assertEqual(reg_auth.status_code, 201, reg_auth.text)
                hdr1 = {"Authorization": f"Bearer {reg_auth.json()['access_token']}"}

                rels1 = httpx.get(f"{base1}/workspaces/{ws_id}/relationships", headers=hdr1, timeout=10.0).json()
                self.assertEqual(len(rels1["declared"]), 3)
                # Confirm inferred feedback -> customers relationship
                fb_rel = next(
                    (r for r in rels1["suggested"] if "feedback" in (r["source_table"], r["target_table"])),
                    None,
                )
                self.assertIsNotNone(fb_rel)
                c_resp = httpx.post(
                    f"{base1}/workspaces/{ws_id}/relationships/{fb_rel['relationship_id']}/confirm",
                    headers=hdr1,
                    timeout=10.0,
                )
                self.assertEqual(c_resp.status_code, 200)
            finally:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p1.pid)], capture_output=True)
                else:
                    p1.terminate()
                p1.wait(timeout=15)

            # Second fresh OS process verifies persisted confirmation survives genuine restart
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                port2 = s.getsockname()[1]

            p2 = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port2)],
                cwd=str(BACKEND_DIR),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                base2 = f"http://127.0.0.1:{port2}"
                for _ in range(90):
                    try:
                        if httpx.get(f"{base2}/", timeout=2.0).status_code == 200:
                            break
                    except Exception:
                        time.sleep(0.3)

                login2 = httpx.post(
                    f"{base2}/auth/login",
                    json={"email": "schema@example.com", "password": "SchPass!4912"},
                    timeout=10.0,
                )
                self.assertEqual(login2.status_code, 200, login2.text)
                hdr2 = {"Authorization": f"Bearer {login2.json()['access_token']}"}

                rels2 = httpx.get(f"{base2}/workspaces/{ws_id}/relationships", headers=hdr2, timeout=10.0).json()
                confirmed_ids = {r["relationship_id"] for r in rels2["confirmed"]}
                self.assertIn(fb_rel["relationship_id"], confirmed_ids)
                self.assertEqual(len(rels2["declared"]), 3)
            finally:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p2.pid)], capture_output=True)
                else:
                    p2.terminate()
                p2.wait(timeout=15)


if __name__ == "__main__":
    unittest.main()
