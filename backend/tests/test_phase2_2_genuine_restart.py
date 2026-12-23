from __future__ import annotations

import hashlib
import os
import shutil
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
from dataset import uploader
from storage import paths
from storage.registry import DatasetRegistry
from storage.schema_recovery import recover_workspace_state


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_server(base_url: str, timeout_s: float = 45.0) -> dict:
    deadline = time.time() + timeout_s
    last_err = None
    while time.time() < deadline:
        try:
            r_root = httpx.get(f"{base_url}/", timeout=2.0)
            if r_root.status_code == 200:
                r_health = httpx.get(f"{base_url}/health", timeout=15.0)
                if r_health.status_code == 200:
                    return r_health.json()
        except Exception as exc:
            last_err = exc
        time.sleep(0.3)
    raise RuntimeError(f"Uvicorn did not become healthy within {timeout_s}s: {last_err}")


class Phase22StoragePathTests(unittest.TestCase):
    def test_default_paths_are_absolute_and_cwd_independent(self):
        orig_env = {
            k: os.environ.get(k)
            for k in (paths.ENV_DATA_DIR, paths.ENV_DB_DIR, paths.ENV_UPLOAD_DIR)
        }
        try:
            for k in orig_env:
                os.environ.pop(k, None)
            db_dir = paths.get_database_directory()
            db_path = paths.get_default_database_path()
            up_dir = paths.get_upload_directory()
            self.assertTrue(db_dir.is_absolute())
            self.assertTrue(db_path.is_absolute())
            self.assertTrue(up_dir.is_absolute())
            self.assertEqual(db_dir, (BACKEND_DIR / "databases").resolve())
            self.assertEqual(up_dir, (BACKEND_DIR / "uploaded_datasets").resolve())
        finally:
            for k, val in orig_env.items():
                if val is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = val

    def test_env_data_root_redirects_all_storage_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig_env = {
                k: os.environ.get(k)
                for k in (paths.ENV_DATA_DIR, paths.ENV_DB_DIR, paths.ENV_UPLOAD_DIR)
            }
            orig_db_dir = database_manager.DATABASE_DIRECTORY
            orig_db_path = database_manager.DATABASE_PATH
            orig_up_dir = uploader.UPLOAD_DIRECTORY
            try:
                os.environ[paths.ENV_DATA_DIR] = tmp
                os.environ.pop(paths.ENV_DB_DIR, None)
                os.environ.pop(paths.ENV_UPLOAD_DIR, None)
                db_dir, db_path = database_manager.refresh_storage_paths()
                up_dir = uploader.refresh_upload_directory()

                expected_root = Path(tmp).resolve()
                self.assertEqual(db_dir, expected_root / "databases")
                self.assertEqual(db_path, expected_root / "databases" / "nl_to_sql.db")
                self.assertEqual(up_dir, expected_root / "uploaded_datasets")

                reg = DatasetRegistry()
                self.assertEqual(reg.registry_path, expected_root / "databases" / "registry.db")
            finally:
                database_manager.DATABASE_DIRECTORY = orig_db_dir
                database_manager.DATABASE_PATH = orig_db_path
                uploader.UPLOAD_DIRECTORY = orig_up_dir
                for k, val in orig_env.items():
                    if val is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = val

    def test_registry_idempotent_initialization_prevents_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig_db_dir = database_manager.DATABASE_DIRECTORY
            orig_db_path = database_manager.DATABASE_PATH
            try:
                database_manager.DATABASE_DIRECTORY = Path(tmp) / "databases"
                database_manager.DATABASE_PATH = database_manager.DATABASE_DIRECTORY / "nl_to_sql.db"
                database_manager.DATABASE_DIRECTORY.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(database_manager.DATABASE_PATH)) as conn:
                    conn.execute("CREATE TABLE legacy_tbl (id INTEGER, name TEXT)")
                    conn.execute("INSERT INTO legacy_tbl VALUES (1, 'A')")
                    conn.commit()

                reg1 = DatasetRegistry()
                ws1 = reg1.ensure_default_workspace()
                ws2 = reg1.ensure_default_workspace()
                reg2 = DatasetRegistry()
                ws3 = reg2.ensure_default_workspace()

                self.assertEqual(ws1["workspace_id"], "default")
                self.assertEqual(ws2["database_path"], ws3["database_path"])
                self.assertTrue(Path(ws1["database_path"]).is_absolute())
                self.assertEqual(len(reg2.list_workspaces()), 1)
                self.assertEqual(len(reg2.list_datasets("default")), 1)
            finally:
                database_manager.DATABASE_DIRECTORY = orig_db_dir
                database_manager.DATABASE_PATH = orig_db_path


class Phase22GenuineProcessRestartTests(unittest.TestCase):
    def _spawn_uvicorn(self, staging_dir: Path, port: int, cwd: Path) -> subprocess.Popen:
        env = os.environ.copy()
        env[paths.ENV_DATA_DIR] = str(staging_dir)
        env.pop(paths.ENV_DB_DIR, None)
        env.pop(paths.ENV_UPLOAD_DIR, None)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{BACKEND_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(BACKEND_DIR)

        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ]
        return subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    @staticmethod
    def _stop_uvicorn(proc: subprocess.Popen) -> int:
        if proc.poll() is None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                )
            else:
                proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        return int(proc.returncode if proc.returncode is not None else 0)

    def test_genuine_uvicorn_process_restart_and_workspace_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp).resolve()
            alt_cwd = staging / "runner_cwd"
            alt_cwd.mkdir(parents=True, exist_ok=True)

            port1 = _free_port()
            base1 = f"http://127.0.0.1:{port1}"
            proc1 = self._spawn_uvicorn(staging, port1, cwd=alt_cwd)
            try:
                health1 = _wait_for_server(base1)
                expected_reg = (staging / "databases" / "registry.db").resolve()
                self.assertNotIn("registry_path", health1)
                self.assertTrue(health1.get("registry_ready"))
                self.assertTrue(expected_reg.exists())

                reg_auth = httpx.post(
                    f"{base1}/auth/register",
                    json={"email": "ops@example.com", "password": "RstPass!9274", "display_name": "Ops"},
                )
                self.assertEqual(reg_auth.status_code, 201, reg_auth.text)
                hdr1 = {"Authorization": f"Bearer {reg_auth.json()['access_token']}"}

                # Create isolated workspaces + related tables in ws_rel
                ws_a = httpx.post(f"{base1}/workspaces", json={"name": "Alpha", "workspace_id": "ws_alpha"}, headers=hdr1).json()["workspace"]
                ws_b = httpx.post(f"{base1}/workspaces", json={"name": "Beta", "workspace_id": "ws_beta"}, headers=hdr1).json()["workspace"]
                ws_rel = httpx.post(f"{base1}/workspaces", json={"name": "Related", "workspace_id": "ws_rel"}, headers=hdr1).json()["workspace"]
                self.assertNotEqual(ws_a["database_path"], ws_b["database_path"])

                csv_a = b"Student Name,Student Name,Department,Marks\nRavi,Ravi,CSE,85\nPriya,Priya,ECE,91\n"
                up_a = httpx.post(
                    f"{base1}/upload",
                    data={"workspace_id": "ws_alpha"},
                    files={"file": ("students.csv", csv_a, "text/csv")},
                    headers=hdr1,
                )
                self.assertEqual(up_a.status_code, 200, up_a.text)
                ds_a = up_a.json()

                up_b = httpx.post(
                    f"{base1}/upload",
                    data={"workspace_id": "ws_beta"},
                    files={"file": ("orders.csv", b"order_id,amount\n10,250\n", "text/csv")},
                    headers=hdr1,
                )
                self.assertEqual(up_b.status_code, 200, up_b.text)
                ds_b = up_b.json()

                up_rel = httpx.post(
                    f"{base1}/upload-multiple",
                    data={"workspace_id": "ws_rel"},
                    files=[
                        ("files", ("customers.csv", b"customer_id,city\n1,Guntur\n", "text/csv")),
                        ("files", ("purchases.csv", b"purchase_id,customer_id,total\n5,1,99\n", "text/csv")),
                    ],
                    headers=hdr1,
                )
                self.assertEqual(up_rel.status_code, 200, up_rel.text)
                pid1 = proc1.pid
            finally:
                self._stop_uvicorn(proc1)

            self.assertIsNotNone(proc1.poll(), "First Uvicorn process must have exited cleanly")

            # Start completely fresh OS process on a new port pointing to same staging dir
            port2 = _free_port()
            base2 = f"http://127.0.0.1:{port2}"
            proc2 = self._spawn_uvicorn(staging, port2, cwd=alt_cwd)
            try:
                health2 = _wait_for_server(base2)
                pid2 = proc2.pid
                self.assertNotEqual(pid1, pid2)
                self.assertTrue(health2.get("registry_ready"))

                login2 = httpx.post(
                    f"{base2}/auth/login",
                    json={"email": "ops@example.com", "password": "RstPass!9274"},
                )
                self.assertEqual(login2.status_code, 200, login2.text)
                hdr2 = {"Authorization": f"Bearer {login2.json()['access_token']}"}

                # Recover workspaces & datasets without re-uploading
                ws_ids = {w["workspace_id"] for w in httpx.get(f"{base2}/workspaces", headers=hdr2).json()["workspaces"]}
                self.assertTrue({"default", "ws_alpha", "ws_beta", "ws_rel"}.issubset(ws_ids))

                rec_a = httpx.get(f"{base2}/datasets/{ds_a['dataset_id']}", params={"workspace_id": "ws_alpha"}, headers=hdr2)
                self.assertEqual(rec_a.status_code, 200)
                rec_a_data = rec_a.json()["dataset"]
                self.assertEqual(rec_a_data["table_name"], ds_a["table_name"])
                self.assertEqual(rec_a_data["row_count"], 2)
                self.assertTrue(len(rec_a_data["column_mapping"]) == 4)

                # Profile & Schema recovery
                prof_a = httpx.get(f"{base2}/datasets/{ds_a['dataset_id']}/profile", params={"workspace_id": "ws_alpha"}, headers=hdr2)
                self.assertEqual(prof_a.status_code, 200)
                schema_a = httpx.get(f"{base2}/schema", params={"workspace_id": "ws_alpha"}, headers=hdr2).json()
                self.assertEqual(schema_a["tables"], [ds_a["table_name"]])

                schema_b = httpx.get(f"{base2}/schema", params={"workspace_id": "ws_beta"}, headers=hdr2).json()
                self.assertEqual(schema_b["tables"], [ds_b["table_name"]])

                schema_rel = httpx.get(f"{base2}/schema", params={"workspace_id": "ws_rel"}, headers=hdr2).json()
                self.assertEqual(sorted(schema_rel["tables"]), ["customers", "purchases"])

                # Cross-workspace isolation across restart
                self.assertEqual(
                    httpx.get(f"{base2}/datasets/{ds_b['dataset_id']}", params={"workspace_id": "ws_alpha"}, headers=hdr2).status_code,
                    403,
                )
                self.assertEqual(
                    httpx.get(f"{base2}/datasets/{ds_a['dataset_id']}", params={"workspace_id": "ws_beta"}, headers=hdr2).status_code,
                    403,
                )

                # Verify physical SQLite rows persisted cleanly
                with closing(sqlite3.connect(f"file:{ws_a['database_path']}?mode=ro", uri=True)) as conn:
                    rows = conn.execute(f'SELECT student_name, Department, Marks FROM "{ds_a["table_name"]}"').fetchall()
                    self.assertEqual(rows, [("Ravi", "CSE", 85), ("Priya", "ECE", 91)])
            finally:
                self._stop_uvicorn(proc2)

            self.assertIsNotNone(proc2.poll())

    def test_synthetic_legacy_default_database_bootstrapped_after_genuine_startup(self):
        """Self-contained isolated verification of legacy default DB bootstrap without production data."""
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp).resolve()
            db_dir = staging / "databases"
            db_dir.mkdir(parents=True, exist_ok=True)
            staged_legacy = db_dir / "nl_to_sql.db"
            with closing(sqlite3.connect(staged_legacy)) as conn:
                conn.execute("CREATE TABLE hospital (id INTEGER PRIMARY KEY, name TEXT)")
                conn.execute("INSERT INTO hospital VALUES (1, 'General')")
                conn.execute("CREATE TABLE hospital_data_1 (id INTEGER PRIMARY KEY, dept TEXT)")
                conn.execute("INSERT INTO hospital_data_1 VALUES (10, 'Cardiology')")
                conn.commit()
            before_sha = hashlib.sha256(staged_legacy.read_bytes()).hexdigest()

            port = _free_port()
            base = f"http://127.0.0.1:{port}"
            proc = self._spawn_uvicorn(staging, port, cwd=staging)
            try:
                health = _wait_for_server(base)
                self.assertTrue(health["database_loaded"])
                self.assertTrue(health["schema_loaded"])
                reg_auth = httpx.post(
                    f"{base}/auth/register",
                    json={"email": "legacy@example.com", "password": "LegPass!8361", "display_name": "Legacy Admin"},
                )
                self.assertEqual(reg_auth.status_code, 201, reg_auth.text)
                hdr = {"Authorization": f"Bearer {reg_auth.json()['access_token']}"}
                schema = httpx.get(f"{base}/schema", headers=hdr).json()
                self.assertEqual(sorted(schema["tables"]), ["hospital", "hospital_data_1"])
                ds_list = httpx.get(f"{base}/datasets", headers=hdr).json()["datasets"]
                self.assertEqual(len(ds_list), 2)
                after_sha = hashlib.sha256(staged_legacy.read_bytes()).hexdigest()
                self.assertEqual(before_sha, after_sha)
            finally:
                self._stop_uvicorn(proc)

    def test_legacy_default_database_bootstrapped_after_genuine_startup(self):
        real_legacy = BACKEND_DIR / "databases" / "nl_to_sql.db"
        if not real_legacy.exists() or real_legacy.stat().st_size == 0:
            self.skipTest("Production nl_to_sql.db not present or empty (0 bytes)")

        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp).resolve()
            db_dir = staging / "databases"
            db_dir.mkdir(parents=True, exist_ok=True)
            staged_legacy = db_dir / "nl_to_sql.db"
            shutil.copy2(real_legacy, staged_legacy)
            before_sha = hashlib.sha256(staged_legacy.read_bytes()).hexdigest()

            port = _free_port()
            base = f"http://127.0.0.1:{port}"
            proc = self._spawn_uvicorn(staging, port, cwd=staging)
            try:
                health = _wait_for_server(base)
                self.assertTrue(health["database_loaded"])
                self.assertTrue(health["schema_loaded"])
                reg_auth = httpx.post(
                    f"{base}/auth/register",
                    json={"email": "legacy@example.com", "password": "LegPass!8361", "display_name": "Legacy Admin"},
                )
                self.assertEqual(reg_auth.status_code, 201, reg_auth.text)
                hdr = {"Authorization": f"Bearer {reg_auth.json()['access_token']}"}
                schema = httpx.get(f"{base}/schema", headers=hdr).json()
                self.assertEqual(sorted(schema["tables"]), ["hospital", "hospital_data_1"])
                ds_list = httpx.get(f"{base}/datasets", headers=hdr).json()["datasets"]
                self.assertEqual(len(ds_list), 2)
                after_sha = hashlib.sha256(staged_legacy.read_bytes()).hexdigest()
                self.assertEqual(before_sha, after_sha)
            finally:
                self._stop_uvicorn(proc)


if __name__ == "__main__":
    unittest.main()
