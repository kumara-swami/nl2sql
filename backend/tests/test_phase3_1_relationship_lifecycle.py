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

import httpx
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main
from database import database_manager
from database.schema_extractor import clear_schema_cache, extract_schema
from dataset import uploader
from intelligence.query_planner import QueryPlanner
from intelligence.question_analyzer import QuestionAnalyzer
from storage import paths
from storage.registry import DatasetRegistry, StaleRelationshipError
from storage.schema_recovery import recover_workspace_state


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server(base_url: str, timeout_s: float = 45.0) -> dict:
    deadline = time.time() + timeout_s
    last_err = None
    while time.time() < deadline:
        try:
            root_resp = httpx.get(f"{base_url}/", timeout=2.0)
            if root_resp.status_code == 200:
                health_resp = httpx.get(f"{base_url}/health", timeout=15.0)
                if health_resp.status_code == 200:
                    return health_resp.json()
        except Exception as exc:
            last_err = exc
        time.sleep(0.3)
    raise RuntimeError(f"Uvicorn did not become healthy within {timeout_s}s: {last_err}")


def _spawn_uvicorn(staging_dir: Path, port: int) -> subprocess.Popen:
    env = os.environ.copy()
    env[paths.ENV_DATA_DIR] = str(staging_dir)
    env.pop(paths.ENV_DB_DIR, None)
    env.pop(paths.ENV_UPLOAD_DIR, None)
    return subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-m",
            "uvicorn",
            "main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )


def _stop_uvicorn(proc: subprocess.Popen, timeout_s: float = 15.0) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
    if proc.stdout is not None:
        proc.stdout.close()
    if proc.stderr is not None:
        proc.stderr.close()


class Phase31RelationshipLifecycleTests(unittest.TestCase):
    def setUp(self):
        clear_schema_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.staging = Path(self._tmp.name).resolve()

        self._orig_env_data = os.environ.get(paths.ENV_DATA_DIR)
        self._orig_db_dir = database_manager.DATABASE_DIRECTORY
        self._orig_db_path = database_manager.DATABASE_PATH
        self._orig_up_dir = uploader.UPLOAD_DIRECTORY
        self._orig_registry = main.dataset_registry
        self._orig_active_ws = main.active_workspace_id
        self._orig_active_db = main.current_database_path
        self._orig_schema = main.current_schema
        self._orig_profile = main.current_schema_profile
        self._orig_qwen = main.qwen_client

        os.environ[paths.ENV_DATA_DIR] = str(self.staging)
        database_manager.refresh_storage_paths()
        uploader.refresh_upload_directory()
        main.dataset_registry = DatasetRegistry(self.staging / "databases" / "registry.db")
        main.dataset_registry.ensure_default_workspace()
        main.active_workspace_id = "default"
        main.current_database_path = str(database_manager.DATABASE_PATH)
        main.current_schema = None
        main.current_schema_profile = None
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        self.client = TestClient(main.app)
        from tests.auth_test_helper import make_admin_headers
        make_admin_headers(self.client)

    def tearDown(self):
        self.client.close()
        main.dataset_registry = self._orig_registry
        main.active_workspace_id = self._orig_active_ws
        main.current_database_path = self._orig_active_db
        main.current_schema = self._orig_schema
        main.current_schema_profile = self._orig_profile
        main.qwen_client = self._orig_qwen
        database_manager.DATABASE_DIRECTORY = self._orig_db_dir
        database_manager.DATABASE_PATH = self._orig_db_path
        uploader.UPLOAD_DIRECTORY = self._orig_up_dir
        if self._orig_env_data is None:
            os.environ.pop(paths.ENV_DATA_DIR, None)
        else:
            os.environ[paths.ENV_DATA_DIR] = self._orig_env_data
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        clear_schema_cache()
        self._tmp.cleanup()

    def test_01_registry_migration_safe_and_idempotent(self):
        reg = DatasetRegistry(self.staging / "databases" / "idempotent_reg.db")
        reg.initialize()
        reg.create_workspace("WS Alpha", workspace_id="ws_alpha")
        ws = reg.get_workspace("ws_alpha")
        db_path = Path(ws["database_path"])
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("CREATE TABLE t1 (ref_id INTEGER, title TEXT)")
            conn.execute("CREATE TABLE t2 (ref_id INTEGER, amount REAL)")
            conn.executemany("INSERT INTO t1 VALUES (?, ?)", [(1, "A"), (2, "B"), (3, "C")])
            conn.executemany("INSERT INTO t2 VALUES (?, ?)", [(1, 10.0), (2, 20.0), (3, 30.0)])
            conn.commit()
        for t in ("t1", "t2"):
            reg.register_dataset("ws_alpha", f"{t}.csv", "", "", "sqlite_test", t, 3, 2)

        state1 = recover_workspace_state(reg, "ws_alpha")
        rel_id = state1["relationships"][0]["relationship_id"]
        reg.confirm_relationship("ws_alpha", rel_id, active_schema=state1["schema"])

        # Re-running initialize must preserve rows, confirmations, and schema cleanly
        reg.initialize()
        reg.initialize()
        rels_after = reg.list_relationships("ws_alpha", include_stale=True)
        self.assertEqual(len(rels_after), 1)
        self.assertEqual(rels_after[0]["relationship_id"], rel_id)
        self.assertEqual(rels_after[0]["status"], "confirmed")

    def test_02_schema_change_stale_exclusion_and_explicit_reconfirm(self):
        self.client.post("/workspaces", json={"name": "Stale WS", "workspace_id": "ws_stale"})
        up = self.client.post(
            "/upload-multiple",
            data={"workspace_id": "ws_stale"},
            files=[
                ("files", ("accounts.csv", b"acct_id,owner_name\n101,Alice\n102,Bob\n103,Cara\n", "text/csv")),
                ("files", ("invoices.csv", b"inv_id,acct_id,amount\n1,101,250\n2,102,175\n3,103,90\n", "text/csv")),
            ],
        )
        self.assertEqual(up.status_code, 200)

        listed = self.client.get("/workspaces/ws_stale/relationships").json()
        self.assertEqual(len(listed["suggested"]), 1)
        rel_id = listed["suggested"][0]["relationship_id"]
        fp_before = listed["schema_fingerprint"]

        conf = self.client.post(f"/workspaces/ws_stale/relationships/{rel_id}/confirm")
        self.assertEqual(conf.status_code, 200)
        self.assertEqual(conf.json()["relationship"]["status"], "confirmed")

        # 1. Non-breaking table mutation (adds column) -> fingerprint changes -> status='stale'
        ws = main.dataset_registry.get_workspace("ws_stale")
        with closing(sqlite3.connect(ws["database_path"])) as conn:
            conn.execute("ALTER TABLE accounts ADD COLUMN region TEXT")
            conn.commit()
        clear_schema_cache()

        rec_after = self.client.get("/workspaces/ws_stale/relationships", params={"include_stale": True}).json()
        self.assertNotEqual(rec_after["schema_fingerprint"], fp_before)
        self.assertEqual(len(rec_after["stale"]), 1)
        self.assertEqual(rec_after["stale"][0]["relationship_id"], rel_id)
        self.assertEqual(rec_after["graph"]["approved_count"], 0)

        # Repeated recovery must NOT auto-restore stale relationship
        rec_repeat = recover_workspace_state(main.dataset_registry, "ws_stale")
        planner = QueryPlanner(rec_repeat["schema"], relationship_graph=rec_repeat["relationship_graph"])
        analysis = QuestionAnalyzer(rec_repeat["schema"]).analyze("Show owner_name and amount across accounts and invoices")
        plan_stale = planner.build_plan(analysis)
        self.assertNotEqual(plan_stale["join"]["status"], "approved")
        self.assertEqual(plan_stale["join"]["approved_path"], [])

        # Standard confirm without explicit reconfirm returns 409
        self.assertEqual(self.client.post(f"/workspaces/ws_stale/relationships/{rel_id}/confirm").status_code, 409)

        # Explicit reconfirmation against current valid schema restores confirmation
        reconf = self.client.post(
            f"/workspaces/ws_stale/relationships/{rel_id}/confirm",
            params={"reconfirm": True},
        )
        self.assertEqual(reconf.status_code, 200)
        self.assertEqual(reconf.json()["relationship"]["status"], "confirmed")

        rec_reconf = recover_workspace_state(main.dataset_registry, "ws_stale")
        plan_ok = QueryPlanner(
            rec_reconf["schema"],
            relationship_graph=rec_reconf["relationship_graph"],
        ).build_plan(QuestionAnalyzer(rec_reconf["schema"]).analyze("Show owner_name and amount across accounts and invoices"))
        self.assertEqual(plan_ok["join"]["status"], "approved")
        self.assertEqual(len(plan_ok["join"]["approved_path"]), 1)

        # 2. Breaking schema change (replace join values with disjoint keys so discovery disappears)
        with closing(sqlite3.connect(ws["database_path"])) as conn:
            conn.execute("UPDATE invoices SET acct_id = acct_id + 9000")
            conn.execute("INSERT INTO invoices VALUES (4, 9999, 50)")
            conn.commit()
        clear_schema_cache()

        rec_broken = self.client.get("/workspaces/ws_stale/relationships", params={"include_stale": True}).json()
        self.assertEqual(len(rec_broken["stale"]), 1)
        # Even explicit reconfirm=True must fail when underlying relationship is no longer valid/discovered
        self.assertEqual(
            self.client.post(
                f"/workspaces/ws_stale/relationships/{rel_id}/confirm",
                params={"reconfirm": True},
            ).status_code,
            409,
        )

    def test_03_declared_fk_and_composite_key_compatibility(self):
        self.client.post("/workspaces", json={"name": "FK WS", "workspace_id": "ws_fk"})
        ws = main.dataset_registry.get_workspace("ws_fk")
        db_path = Path(ws["database_path"])
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(
                """
                CREATE TABLE memberships (
                    tenant_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    member_name TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, user_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE audit_logs (
                    log_id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    FOREIGN KEY (tenant_id, user_id) REFERENCES memberships(tenant_id, user_id)
                )
                """
            )
            conn.executemany(
                "INSERT INTO memberships VALUES (?, ?, ?)",
                [(1, 10, "Kiran"), (1, 20, "Neha"), (2, 10, "Arjun")],
            )
            conn.executemany(
                "INSERT INTO audit_logs VALUES (?, ?, ?, ?)",
                [(1, 1, 10, "login"), (2, 1, 20, "export"), (3, 2, 10, "upload")],
            )
            conn.commit()

        main.dataset_registry.register_dataset("ws_fk", "memberships.csv", "", "", "sqlite_test", "memberships", 3, 3)
        main.dataset_registry.register_dataset("ws_fk", "audit_logs.csv", "", "", "sqlite_test", "audit_logs", 3, 4)

        res1 = recover_workspace_state(main.dataset_registry, "ws_fk")
        declared = [r for r in res1["relationships"] if r["relationship_type"] == "declared_foreign_key"]
        self.assertEqual(len(declared), 1)
        fk_rel = declared[0]
        self.assertEqual(fk_rel["status"], "declared")
        self.assertTrue(fk_rel["is_composite"])
        self.assertEqual(fk_rel["source_columns"], ["tenant_id", "user_id"])
        self.assertEqual(fk_rel["target_columns"], ["tenant_id", "user_id"])

        # Add row & non-FK column -> declared FK MUST NOT become 'suggested'
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("ALTER TABLE audit_logs ADD COLUMN ip_addr TEXT")
            conn.execute("INSERT INTO audit_logs VALUES (4, 1, 10, 'view', '127.0.0.1')")
            conn.commit()
        clear_schema_cache()

        res2 = recover_workspace_state(main.dataset_registry, "ws_fk")
        declared2 = [r for r in res2["relationships"] if r["relationship_id"] == fk_rel["relationship_id"]]
        self.assertEqual(len(declared2), 1)
        self.assertEqual(declared2[0]["status"], "declared")
        self.assertEqual(declared2[0]["relationship_type"], "declared_foreign_key")

        # Simulate restart recovery from fresh DatasetRegistry instance
        fresh_reg = DatasetRegistry(self.staging / "databases" / "registry.db")
        res3 = recover_workspace_state(fresh_reg, "ws_fk")
        self.assertTrue(any(e["relationship_id"] == fk_rel["relationship_id"] and e["status"] == "declared" for e in res3["relationship_graph"].approved_edges))

        # Drop the FK constraint in DDL -> previously declared FK becomes 'stale'
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("DROP TABLE audit_logs")
            conn.execute(
                """
                CREATE TABLE audit_logs (
                    log_id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    action TEXT NOT NULL
                )
                """
            )
            conn.executemany(
                "INSERT INTO audit_logs VALUES (?, ?, ?, ?)",
                [(1, 1, 10, "login"), (2, 1, 20, "export"), (3, 2, 10, "upload")],
            )
            conn.commit()
        clear_schema_cache()

        recover_workspace_state(fresh_reg, "ws_fk")
        all_fk_rows = fresh_reg.list_relationships("ws_fk", include_stale=True)
        old_fk_row = next(r for r in all_fk_rows if r["relationship_id"] == fk_rel["relationship_id"])
        self.assertEqual(old_fk_row["status"], "stale")

    def test_04_api_idempotence_and_cross_workspace_isolation(self):
        self.client.post("/workspaces", json={"name": "Iso A", "workspace_id": "iso_a"})
        self.client.post("/workspaces", json={"name": "Iso B", "workspace_id": "iso_b"})
        self.client.post(
            "/upload-multiple",
            data={"workspace_id": "iso_a"},
            files=[
                ("files", ("dept.csv", b"dept_id,dept_name\n1,Eng\n2,Sales\n3,Ops\n", "text/csv")),
                ("files", ("staff.csv", b"emp_id,dept_id,emp_name\n10,1,Ravi\n11,2,Priya\n12,3,Kiran\n", "text/csv")),
            ],
        )

        rels = self.client.get("/workspaces/iso_a/relationships").json()
        self.assertEqual(len(rels["suggested"]), 1)
        rid = rels["suggested"][0]["relationship_id"]

        # Cross-workspace attempts must fail with 403
        self.assertEqual(self.client.post(f"/workspaces/iso_b/relationships/{rid}/confirm").status_code, 403)
        self.assertEqual(self.client.post(f"/workspaces/iso_b/relationships/{rid}/reject").status_code, 403)
        # Missing ID -> 404
        self.assertEqual(self.client.post("/workspaces/iso_a/relationships/rel_nonexistent/confirm").status_code, 404)

        # Repeated confirm is idempotent
        c1 = self.client.post(f"/workspaces/iso_a/relationships/{rid}/confirm")
        c2 = self.client.post(f"/workspaces/iso_a/relationships/{rid}/confirm")
        self.assertEqual(c1.status_code, 200)
        self.assertEqual(c2.status_code, 200)
        self.assertEqual(c2.json()["relationship"]["status"], "confirmed")

        # Repeated reject is idempotent and excludes from approved edges
        r1 = self.client.post(f"/workspaces/iso_a/relationships/{rid}/reject")
        r2 = self.client.post(f"/workspaces/iso_a/relationships/{rid}/reject")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["relationship"]["status"], "rejected")
        self.assertEqual(r2.json()["graph"]["approved_count"], 0)
        self.assertEqual(r2.json()["graph"]["rejected_count"], 1)


class Phase31GenuineUvicornProcessTests(unittest.TestCase):
    def test_05_two_process_confirm_reject_and_multihop_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp).resolve()
            port1 = _free_port()
            port2 = _free_port()
            url1 = f"http://127.0.0.1:{port1}"
            url2 = f"http://127.0.0.1:{port2}"

            ws_basic = "ws_life_basic"
            ws_chain = "ws_life_chain"
            saved_ids: dict[str, str] = {}
            saved_meta: dict[str, dict] = {}
            chain_rel_ids: list[str] = []

            # ========================================================
            # PROCESS 1: Upload, discover, confirm, reject, shut down
            # ========================================================
            proc1 = _spawn_uvicorn(staging, port1)
            pid1 = proc1.pid
            try:
                _wait_for_server(url1)
                reg_auth = httpx.post(
                    f"{url1}/auth/register",
                    json={"email": "rel@example.com", "password": "RelPass!5832", "display_name": "Rel Admin"},
                    timeout=15.0,
                )
                self.assertEqual(reg_auth.status_code, 201, reg_auth.text)
                hdr1 = {"Authorization": f"Bearer {reg_auth.json()['access_token']}"}

                # Workspace 1: related pairs WITHOUT declared FKs (clients<->orders confirmed, regions<->orders rejected)
                r = httpx.post(f"{url1}/workspaces", json={"name": "Lifecycle Basic", "workspace_id": ws_basic}, headers=hdr1, timeout=15.0)
                self.assertEqual(r.status_code, 200)
                up_basic = httpx.post(
                    f"{url1}/upload-multiple",
                    data={"workspace_id": ws_basic},
                    files=[
                        ("files", ("clients.csv", b"client_id,client_name\n1,Ravi\n2,Priya\n3,Arjun\n", "text/csv")),
                        ("files", ("orders.csv", b"order_id,client_id,region_code,total\n10,1,100,500\n11,2,200,300\n12,3,100,450\n", "text/csv")),
                        ("files", ("regions.csv", b"region_code,region_name\n100,South\n200,North\n300,East\n", "text/csv")),
                    ],
                    headers=hdr1,
                    timeout=30.0,
                )
                self.assertEqual(up_basic.status_code, 200)

                rel_resp = httpx.get(f"{url1}/workspaces/{ws_basic}/relationships", headers=hdr1, timeout=15.0).json()
                suggested = rel_resp["suggested"]
                self.assertGreaterEqual(len(suggested), 2)

                confirm_cand = next(
                    c for c in suggested
                    if {c["source_table"], c["target_table"]} == {"clients", "orders"}
                )
                reject_cand = next(
                    c for c in suggested
                    if {c["source_table"], c["target_table"]} == {"regions", "orders"}
                )
                saved_ids["confirm_id"] = confirm_cand["relationship_id"]
                saved_ids["reject_id"] = reject_cand["relationship_id"]
                saved_meta[saved_ids["confirm_id"]] = confirm_cand
                saved_meta[saved_ids["reject_id"]] = reject_cand

                c_resp = httpx.post(f"{url1}/workspaces/{ws_basic}/relationships/{saved_ids['confirm_id']}/confirm", headers=hdr1, timeout=15.0)
                self.assertEqual(c_resp.status_code, 200)
                self.assertEqual(c_resp.json()["relationship"]["status"], "confirmed")

                rj_resp = httpx.post(f"{url1}/workspaces/{ws_basic}/relationships/{saved_ids['reject_id']}/reject", headers=hdr1, timeout=15.0)
                self.assertEqual(rj_resp.status_code, 200)
                self.assertEqual(rj_resp.json()["relationship"]["status"], "rejected")

                # Workspace 2: 4-table chain customers -> orders -> order_items -> products (NO declared FKs)
                r2 = httpx.post(f"{url1}/workspaces", json={"name": "MultiHop Chain", "workspace_id": ws_chain}, headers=hdr1, timeout=15.0)
                self.assertEqual(r2.status_code, 200)
                up_chain = httpx.post(
                    f"{url1}/upload-multiple",
                    data={"workspace_id": ws_chain},
                    files=[
                        ("files", ("customers.csv", b"customer_id,customer_name\n1,Ravi\n2,Priya\n3,Kiran\n", "text/csv")),
                        ("files", ("orders.csv", b"order_id,customer_id,order_year\n10,1,2026\n11,2,2026\n12,3,2026\n", "text/csv")),
                        ("files", ("order_items.csv", b"item_id,order_id,product_id,qty\n100,10,501,1\n101,11,502,2\n102,12,503,1\n", "text/csv")),
                        ("files", ("products.csv", b"product_id,product_name,price\n501,Laptop,75000\n502,Mouse,1200\n503,Keyboard,2500\n", "text/csv")),
                    ],
                    headers=hdr1,
                    timeout=30.0,
                )
                self.assertEqual(up_chain.status_code, 200)

                chain_rels = httpx.get(f"{url1}/workspaces/{ws_chain}/relationships", headers=hdr1, timeout=15.0).json()["suggested"]
                target_pairs = [
                    {"customers", "orders"},
                    {"orders", "order_items"},
                    {"order_items", "products"},
                ]
                for pair in target_pairs:
                    cand = next(
                        c for c in chain_rels
                        if {c["source_table"], c["target_table"]} == pair
                    )
                    chain_rel_ids.append(cand["relationship_id"])
                    cr = httpx.post(f"{url1}/workspaces/{ws_chain}/relationships/{cand['relationship_id']}/confirm", headers=hdr1, timeout=15.0)
                    self.assertEqual(cr.status_code, 200)
            finally:
                _stop_uvicorn(proc1)
                self.assertIsNotNone(proc1.poll(), f"Process 1 (PID {pid1}) must exit cleanly")

            # ========================================================
            # PROCESS 2: Fresh OS process must recover exact state
            # ========================================================
            proc2 = _spawn_uvicorn(staging, port2)
            pid2 = proc2.pid
            self.assertNotEqual(pid1, pid2)
            try:
                _wait_for_server(url2)
                login2 = httpx.post(
                    f"{url2}/auth/login",
                    json={"email": "rel@example.com", "password": "RelPass!5832"},
                    timeout=15.0,
                )
                self.assertEqual(login2.status_code, 200, login2.text)
                hdr2 = {"Authorization": f"Bearer {login2.json()['access_token']}"}

                ws_list = httpx.get(f"{url2}/workspaces", headers=hdr2, timeout=15.0).json()
                ws_ids = {w["workspace_id"] for w in ws_list["workspaces"]}
                self.assertIn(ws_basic, ws_ids)
                self.assertIn(ws_chain, ws_ids)

                ds_basic = httpx.get(f"{url2}/datasets", params={"workspace_id": ws_basic}, headers=hdr2, timeout=15.0).json()
                self.assertEqual({d["table_name"] for d in ds_basic["datasets"]}, {"clients", "orders", "regions"})

                after_basic = httpx.get(f"{url2}/workspaces/{ws_basic}/relationships", headers=hdr2, timeout=15.0).json()
                confirmed_ids = {r["relationship_id"] for r in after_basic["confirmed"]}
                rejected_ids = {r["relationship_id"] for r in after_basic["rejected"]}
                approved_graph_ids = {e["relationship_id"] for e in after_basic["graph"]["approved_edges"]}

                self.assertIn(saved_ids["confirm_id"], confirmed_ids)
                self.assertIn(saved_ids["reject_id"], rejected_ids)
                self.assertIn(saved_ids["confirm_id"], approved_graph_ids)
                self.assertNotIn(saved_ids["reject_id"], approved_graph_ids)

                # Evidence & confidence survived restart unchanged
                rec_conf = next(r for r in after_basic["confirmed"] if r["relationship_id"] == saved_ids["confirm_id"])
                self.assertEqual(rec_conf["confidence_score"], saved_meta[saved_ids["confirm_id"]]["confidence_score"])
                self.assertTrue(len(rec_conf["evidence"]) >= 1)

                # Querying the REJECTED relationship pair over HTTP must block with disconnected_tables (no LLM call)
                q_rej = httpx.post(
                    f"{url2}/query",
                    json={"query": "Show region_name and total across regions and orders", "workspace_id": ws_basic},
                    headers=hdr2,
                    timeout=30.0,
                ).json()
                self.assertFalse(q_rej["success"])
                self.assertTrue(q_rej["requires_clarification"])
                self.assertEqual(q_rej["clarification_type"], "disconnected_tables")

                # Chain workspace graph recovered cleanly
                after_chain = httpx.get(f"{url2}/workspaces/{ws_chain}/relationships", headers=hdr2, timeout=15.0).json()
                self.assertEqual(after_chain["graph"]["approved_count"], 3)
                self.assertEqual({r["relationship_id"] for r in after_chain["confirmed"]}, set(chain_rel_ids))
            finally:
                _stop_uvicorn(proc2)
                self.assertIsNotNone(proc2.poll())

            # Verify recovered graph + QueryPlanner on Process 2's persistent DB/registry state
            fresh_reg = DatasetRegistry(staging / "databases" / "registry.db")
            rec_basic = recover_workspace_state(fresh_reg, ws_basic)
            plan_basic_ok = QueryPlanner(
                rec_basic["schema"],
                relationship_graph=rec_basic["relationship_graph"],
            ).build_plan(QuestionAnalyzer(rec_basic["schema"]).analyze("Show client_name and total from clients and orders"))
            self.assertEqual(plan_basic_ok["join"]["status"], "approved")
            self.assertEqual(len(plan_basic_ok["join"]["approved_path"]), 1)
            self.assertEqual(plan_basic_ok["join"]["approved_path"][0]["relationship_id"], saved_ids["confirm_id"])

            plan_basic_rej = QueryPlanner(
                rec_basic["schema"],
                relationship_graph=rec_basic["relationship_graph"],
            ).build_plan(QuestionAnalyzer(rec_basic["schema"]).analyze("Show region_name and total from regions and orders"))
            self.assertEqual(plan_basic_rej["join"]["status"], "disconnected")
            self.assertEqual(plan_basic_rej["join"]["approved_path"], [])

            rec_chain = recover_workspace_state(fresh_reg, ws_chain)
            plan_chain = QueryPlanner(
                rec_chain["schema"],
                relationship_graph=rec_chain["relationship_graph"],
            ).build_plan(QuestionAnalyzer(rec_chain["schema"]).analyze("Show customer_name and product_name from customers and products"))
            self.assertEqual(plan_chain["join"]["status"], "approved")
            self.assertEqual(plan_chain["intermediate_tables"], ["orders", "order_items"])
            self.assertEqual(len(plan_chain["join"]["approved_path"]), 3)
            self.assertEqual(len(plan_chain["join"]["join_predicates"]), 3)
            pred_strings = [p["on"] for p in plan_chain["join"]["join_predicates"]]
            self.assertTrue(any("customer_id" in s for s in pred_strings))
            self.assertTrue(any("order_id" in s for s in pred_strings))
            self.assertTrue(any("product_id" in s for s in pred_strings))
