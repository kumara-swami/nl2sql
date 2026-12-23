from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from config import ConfigurationError, get_settings
from database import database_manager
from dataset import uploader
import main
from scripts import backup_restore
from security.auth_service import AuthService
from security.passwords import (
    PasswordPolicyError,
    hash_password,
    validate_password_policy,
    verify_password,
)
from storage.registry import DatasetRegistry


class _StubLLM:
    def __init__(self, sql: str):
        self.sql = sql
        self.model_name = "stub-phase9"
        self.last_stats = {"model": self.model_name, "elapsed_s": 0.01}

    def check_status(self, timeout=3.0):
        return {"connected": False, "model_available": False, "model": self.model_name, "error": "offline"}

    def generate_sql(self, prompt: str, **kwargs):
        return self.sql


class TestPhase9ConfigValidation(unittest.TestCase):
    def test_production_rejects_wildcard_cors_and_http_and_localhost(self):
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "CORS_ALLOWED_ORIGINS": "*",
            "OLLAMA_BASE_URL": "http://ollama.internal:11434",
            "COOKIE_SECURE": "true",
        }, clear=False):
            with self.assertRaises(ConfigurationError):
                get_settings(strict=True)

        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "CORS_ALLOWED_ORIGINS": "http://app.example.com",
            "OLLAMA_BASE_URL": "http://ollama.internal:11434",
            "COOKIE_SECURE": "true",
        }, clear=False):
            with self.assertRaises(ConfigurationError):
                get_settings(strict=True)

        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "CORS_ALLOWED_ORIGINS": "https://app.example.com",
            "OLLAMA_BASE_URL": "http://localhost:11434",
            "COOKIE_SECURE": "true",
        }, clear=False):
            with self.assertRaises(ConfigurationError):
                get_settings(strict=True)

    def test_production_forbids_disabled_auth_and_insecure_cookie(self):
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "CORS_ALLOWED_ORIGINS": "https://app.example.com",
            "OLLAMA_BASE_URL": "http://ollama.internal:11434",
            "AUTH_ENABLED": "false",
            "COOKIE_SECURE": "true",
        }, clear=False):
            with self.assertRaises(ConfigurationError):
                get_settings(strict=True)

        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "CORS_ALLOWED_ORIGINS": "https://app.example.com",
            "OLLAMA_BASE_URL": "http://ollama.internal:11434",
            "AUTH_ENABLED": "true",
            "COOKIE_SECURE": "false",
        }, clear=False):
            with self.assertRaises(ConfigurationError):
                get_settings(strict=True)

    def test_valid_production_settings_pass(self):
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "CORS_ALLOWED_ORIGINS": "https://app.example.com",
            "OLLAMA_BASE_URL": "http://ollama.internal:11434",
            "AUTH_ENABLED": "true",
            "COOKIE_SECURE": "true",
            "COOKIE_SAMESITE": "lax",
        }, clear=False):
            cfg = get_settings(strict=True)
            self.assertTrue(cfg.is_production)
            self.assertTrue(cfg.auth_enabled)
            self.assertFalse(cfg.expose_docs)


class TestPhase9Passwords(unittest.TestCase):
    def test_password_policy_and_scrypt_hashing(self):
        with self.assertRaises(PasswordPolicyError):
            validate_password_policy("short1!A")
        with self.assertRaises(PasswordPolicyError):
            validate_password_policy("alllowercase123!")
        with self.assertRaises(PasswordPolicyError):
            validate_password_policy("NoSpecialChar123")
        with self.assertRaises(PasswordPolicyError):
            validate_password_policy("aliceStrong123!", email="alice@example.com")

        validate_password_policy("StrongPass!2026", email="alice@example.com")
        h1 = hash_password("StrongPass!2026")
        h2 = hash_password("StrongPass!2026")
        self.assertTrue(h1.startswith("scrypt$"))
        self.assertNotEqual(h1, h2)
        self.assertNotIn("StrongPass!2026", h1)
        self.assertTrue(verify_password("StrongPass!2026", h1))
        self.assertFalse(verify_password("WrongPass!2026", h1))


class TestPhase9SecurityAndRBAC(unittest.TestCase):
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

        main.dataset_registry = DatasetRegistry(registry_path=self.db_dir / "registry.db")
        main.dataset_registry.initialize()
        main.auth_service = AuthService(lambda: main.dataset_registry.registry_path, main.settings)
        main.auth_service.initialize()
        main.rate_limiter.clear()
        main.current_database_path = None
        main.current_schema = None
        main.current_schema_profile = None
        main.active_workspace_id = DatasetRegistry.DEFAULT_WORKSPACE_ID
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()

        self.client = TestClient(main.app)

    def tearDown(self):
        self.client.close()
        main.rate_limiter.clear()
        for p in reversed(self.patches):
            p.stop()
        main.current_database_path = None
        main.current_schema = None
        self.tmp_dir.cleanup()

    def _register(self, email: str, password: str, name: str):
        r = self.client.post(
            "/auth/register",
            json={"email": email, "password": password, "display_name": name},
        )
        self.assertEqual(r.status_code, 201, r.text)
        data = r.json()
        return data["access_token"], data["user"]

    def _auth_hdr(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def test_1_unauthenticated_and_invalid_and_expired_tokens(self):
        # Health endpoints remain accessible & expose degraded model status safely
        h = self.client.get("/health/live")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.json()["status"], "alive")

        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertNotIn("registry_path", health.json())
        self.assertIn("X-Content-Type-Options", health.headers)
        self.assertEqual(health.headers["X-Frame-Options"], "DENY")
        self.assertIn("X-Request-ID", health.headers)

        # Protected endpoints reject unauthenticated access with 401
        for method, url in (
            ("GET", "/workspaces"),
            ("GET", "/datasets"),
            ("GET", "/schema"),
            ("GET", "/admin/users"),
            ("POST", "/query"),
            ("GET", "/auth/me"),
        ):
            res = self.client.request(method, url, json={"query": "hi"} if method == "POST" else None)
            self.assertEqual(res.status_code, 401, f"{method} {url} -> {res.status_code}")

        # Invalid token rejected
        res_bad = self.client.get("/workspaces", headers=self._auth_hdr("not-a-valid-token-at-all"))
        self.assertEqual(res_bad.status_code, 401)

        # Expired token rejected
        token, _ = self._register("admin@example.com", "K9x!vP2#mQ7z", "Admin")
        user_obj = main.auth_service.verify_access_token(token)
        main.auth_service.expire_session_for_testing(user_obj.session_id)
        res_exp = self.client.get("/workspaces", headers=self._auth_hdr(token))
        self.assertEqual(res_exp.status_code, 401)

    def test_2_login_logout_refresh_rotation_and_revocation(self):
        self._register("admin@example.com", "K9x!vP2#mQ7z", "Admin")
        # Logout invalidates token immediately
        login = self.client.post("/auth/login", json={"email": "admin@example.com", "password": "K9x!vP2#mQ7z"})
        self.assertEqual(login.status_code, 200)
        tok1 = login.json()["access_token"]
        self.assertEqual(self.client.get("/auth/me", headers=self._auth_hdr(tok1)).status_code, 200)

        # Refresh rotates token pair
        ref = self.client.post("/auth/refresh")
        self.assertEqual(ref.status_code, 200)
        tok2 = ref.json()["access_token"]
        self.assertNotEqual(tok1, tok2)
        self.assertEqual(self.client.get("/auth/me", headers=self._auth_hdr(tok1)).status_code, 401)
        self.assertEqual(self.client.get("/auth/me", headers=self._auth_hdr(tok2)).status_code, 200)

        # Logout revokes current session
        out = self.client.post("/auth/logout", headers=self._auth_hdr(tok2))
        self.assertEqual(out.status_code, 200)
        self.assertEqual(self.client.get("/auth/me", headers=self._auth_hdr(tok2)).status_code, 401)

        # Disabled account cannot log in
        u_id = login.json()["user"]["user_id"]
        # Wrong password returns generic 401 without revealing whether email exists
        wrong = self.client.post("/auth/login", json={"email": "admin@example.com", "password": "WrongPassword!99"})
        missing = self.client.post("/auth/login", json={"email": "nobody@example.com", "password": "WrongPassword!99"})
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(wrong.json()["detail"], missing.json()["detail"])

        main.auth_service.update_user_status(u_id, "disabled")
        disabled_login = self.client.post("/auth/login", json={"email": "admin@example.com", "password": "K9x!vP2#mQ7z"})
        self.assertEqual(disabled_login.status_code, 401)

    def test_3_rbac_and_cross_user_workspace_isolation(self):
        # First registered user is admin; second and third are normal isolated users
        admin_tok, _ = self._register("root@example.com", "Z4m!qR8#wT2n", "Root")
        alice_tok, alice = self._register("alice@example.com", "B7p!kL3#nW9x", "Alice")
        bob_tok, bob = self._register("bob@example.com", "D5s!hM6#cY4v", "Bob")

        # Non-admin denied on /admin/*
        self.assertEqual(self.client.get("/admin/users", headers=self._auth_hdr(alice_tok)).status_code, 403)
        self.assertEqual(self.client.get("/admin/audit-events", headers=self._auth_hdr(alice_tok)).status_code, 403)
        self.assertEqual(self.client.get("/admin/users", headers=self._auth_hdr(admin_tok)).status_code, 200)

        # Alice creates a workspace & uploads two related CSVs
        ws_a = self.client.post(
            "/workspaces",
            json={"name": "Alice Secret", "workspace_id": "alice_secret"},
            headers=self._auth_hdr(alice_tok),
        )
        self.assertEqual(ws_a.status_code, 200, ws_a.text)

        csv1 = b"student_id,name\n1,Aarav\n2,Diya\n"
        csv2 = b"student_id,score\n1,91\n2,84\n"
        up1 = self.client.post(
            "/upload",
            data={"workspace_id": "alice_secret"},
            files={"file": ("students.csv", io.BytesIO(csv1), "text/csv")},
            headers=self._auth_hdr(alice_tok),
        )
        self.assertEqual(up1.status_code, 200, up1.text)
        ds_id = up1.json()["dataset"]["dataset_id"]

        up2 = self.client.post(
            "/upload",
            data={"workspace_id": "alice_secret"},
            files={"file": ("scores.csv", io.BytesIO(csv2), "text/csv")},
            headers=self._auth_hdr(alice_tok),
        )
        self.assertEqual(up2.status_code, 200, up2.text)

        # Alice creates a conversation
        conv = self.client.post(
            "/workspaces/alice_secret/conversations",
            json={"title": "Private Thread"},
            headers=self._auth_hdr(alice_tok),
        )
        self.assertEqual(conv.status_code, 200)
        cid = conv.json()["conversation"]["conversation_id"]

        # Bob MUST be denied (403) across EVERY Alice resource
        self.assertEqual(self.client.get("/workspaces/alice_secret", headers=self._auth_hdr(bob_tok)).status_code, 403)
        self.assertEqual(self.client.get("/datasets?workspace_id=alice_secret", headers=self._auth_hdr(bob_tok)).status_code, 403)
        self.assertEqual(self.client.get(f"/datasets/{ds_id}", headers=self._auth_hdr(bob_tok)).status_code, 403)
        self.assertEqual(self.client.get(f"/datasets/{ds_id}/schema", headers=self._auth_hdr(bob_tok)).status_code, 403)
        self.assertEqual(self.client.delete(f"/datasets/{ds_id}", headers=self._auth_hdr(bob_tok)).status_code, 403)
        self.assertEqual(self.client.get("/schema?workspace_id=alice_secret", headers=self._auth_hdr(bob_tok)).status_code, 403)
        self.assertEqual(self.client.get(f"/workspaces/alice_secret/conversations/{cid}", headers=self._auth_hdr(bob_tok)).status_code, 403)
        self.assertEqual(self.client.post(f"/workspaces/alice_secret/conversations/{cid}/messages", json={"message": "hi"}, headers=self._auth_hdr(bob_tok)).status_code, 403)
        self.assertEqual(self.client.post("/query", json={"workspace_id": "alice_secret", "query": "hi"}, headers=self._auth_hdr(bob_tok)).status_code, 403)
        self.assertEqual(self.client.get("/workspaces/alice_secret/relationships", headers=self._auth_hdr(bob_tok)).status_code, 403)

        # Bob's workspace list does NOT include Alice's workspace
        bob_ws = self.client.get("/workspaces", headers=self._auth_hdr(bob_tok)).json()["workspaces"]
        self.assertNotIn("alice_secret", [w["workspace_id"] for w in bob_ws])

        # Alice adds Bob as 'member' -> Bob can READ & list, NOT upload/delete/confirm/manage
        add_m = self.client.post(
            "/workspaces/alice_secret/members",
            json={"email": "bob@example.com", "role": "member"},
            headers=self._auth_hdr(alice_tok),
        )
        self.assertEqual(add_m.status_code, 200, add_m.text)

        self.assertEqual(self.client.get("/workspaces/alice_secret", headers=self._auth_hdr(bob_tok)).status_code, 200)
        self.assertEqual(self.client.get(f"/datasets/{ds_id}", headers=self._auth_hdr(bob_tok)).status_code, 200)

        # Member write restrictions -> 403
        self.assertEqual(
            self.client.post(
                "/upload",
                data={"workspace_id": "alice_secret"},
                files={"file": ("evil.csv", io.BytesIO(csv1), "text/csv")},
                headers=self._auth_hdr(bob_tok),
            ).status_code,
            403,
        )
        self.assertEqual(self.client.delete(f"/datasets/{ds_id}", headers=self._auth_hdr(bob_tok)).status_code, 403)
        rels = self.client.get("/workspaces/alice_secret/relationships?include_stale=true", headers=self._auth_hdr(alice_tok)).json()["relationships"]
        if rels:
            rid = rels[0]["relationship_id"]
            self.assertEqual(
                self.client.post(f"/workspaces/alice_secret/relationships/{rid}/confirm", headers=self._auth_hdr(bob_tok)).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(f"/workspaces/alice_secret/relationships/{rid}/reject", headers=self._auth_hdr(bob_tok)).status_code,
                403,
            )
        self.assertEqual(
            self.client.get("/workspaces/alice_secret/members", headers=self._auth_hdr(bob_tok)).status_code,
            403,
        )

    def test_4_upload_validation_path_traversal_oversize_and_sql_security(self):
        tok, _ = self._register("owner@example.com", "F2j!tN9#pV5q", "Owner")
        self.client.post("/workspaces", json={"name": "Sec WS", "workspace_id": "sec_ws"}, headers=self._auth_hdr(tok))

        # Malformed file (binary masquerading as CSV)
        bad = self.client.post(
            "/upload",
            data={"workspace_id": "sec_ws"},
            files={"file": ("fake.csv", io.BytesIO(b"PK\x03\x04\x00\x00\x00\x00"), "text/csv")},
            headers=self._auth_hdr(tok),
        )
        self.assertEqual(bad.status_code, 400)

        # Path traversal filename rejected
        trav = self.client.post(
            "/upload",
            data={"workspace_id": "sec_ws"},
            files={"file": ("../../etc/passwd.csv", io.BytesIO(b"a,b\n1,2\n"), "text/csv")},
            headers=self._auth_hdr(tok),
        )
        self.assertEqual(trav.status_code, 400)

        # Oversized upload rejected via Content-Length cap (413)
        big_res = self.client.post(
            "/upload",
            headers={**self._auth_hdr(tok), "Content-Length": str(50 * 1024 * 1024)},
            content=b"x",
        )
        self.assertEqual(big_res.status_code, 413)

        # Valid upload + destructive SQL rejection intact
        ok = self.client.post(
            "/upload",
            data={"workspace_id": "sec_ws"},
            files={"file": ("safe.csv", io.BytesIO(b"id,val\n1,10\n2,20\n"), "text/csv")},
            headers=self._auth_hdr(tok),
        )
        self.assertEqual(ok.status_code, 200, ok.text)
        tbl = ok.json()["table_name"]

        with patch.object(main, "qwen_client", _StubLLM(f"DROP TABLE {tbl};")):
            q = self.client.post(
                "/query",
                json={"workspace_id": "sec_ws", "query": f"Show all rows from {tbl}"},
                headers=self._auth_hdr(tok),
            )
        self.assertFalse(q.json().get("success", True))
        self.assertEqual(q.json().get("error_category"), "sql_validation_failure")

        # Sensitive path leakage prevented on 404/error
        miss = self.client.get("/workspaces/no_such_ws", headers=self._auth_hdr(tok))
        self.assertIn(miss.status_code, (403, 404))
        self.assertNotIn("C:\\", miss.text)

    def test_5_rate_limiting_enforced(self):
        main.rate_limiter.clear()
        limit = main.settings.rate_limit_auth_per_min
        statuses = []
        for _ in range(limit + 2):
            res = self.client.post(
                "/auth/login",
                json={"email": "nobody@example.com", "password": "BadPassword!1"},
            )
            statuses.append(res.status_code)
        self.assertIn(429, statuses)

    def test_6_csrf_origin_validation_cookie_attrs_reuse_and_lockout(self):
        main.rate_limiter.clear()
        self._register("secuser@example.com", "M8k!wP3#vR9q", "SecUser")
        login = self.client.post(
            "/auth/login",
            json={"email": "secuser@example.com", "password": "M8k!wP3#vR9q"},
        )
        self.assertEqual(login.status_code, 200)
        set_cookie = login.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", set_cookie)
        self.assertIn("samesite=lax", set_cookie)
        self.assertIn("path=/auth", set_cookie)
        old_refresh = self.client.cookies.get(main.settings.refresh_cookie_name)
        self.assertTrue(old_refresh)

        # Foreign Origin on /auth/refresh and /auth/logout MUST fail with 403 without revoking session
        csrf_ref = self.client.post("/auth/refresh", headers={"Origin": "https://evil.example"})
        self.assertEqual(csrf_ref.status_code, 403)
        csrf_site = self.client.post("/auth/refresh", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(csrf_site.status_code, 403)
        csrf_out = self.client.post("/auth/logout", headers={"Origin": "https://evil.example"})
        self.assertEqual(csrf_out.status_code, 403)

        # Valid Origin succeeds and rotates refresh token; reusing old refresh token returns 401
        ok_ref = self.client.post("/auth/refresh", headers={"Origin": "http://localhost:5173"})
        self.assertEqual(ok_ref.status_code, 200)
        self.client.cookies.clear()
        reuse_explicit = self.client.post("/auth/refresh", json={"refresh_token": old_refresh})
        self.assertEqual(reuse_explicit.status_code, 401)

        # Account lockout after max_login_failures (5): 6th attempt even with CORRECT password fails
        main.rate_limiter.clear()
        for _ in range(main.settings.max_login_failures):
            fail = self.client.post(
                "/auth/login",
                json={"email": "secuser@example.com", "password": "WrongPassword!99"},
            )
            self.assertEqual(fail.status_code, 401)
        locked = self.client.post(
            "/auth/login",
            json={"email": "secuser@example.com", "password": "M8k!wP3#vR9q"},
        )
        self.assertEqual(locked.status_code, 401)
        self.assertIn("locked", locked.json()["detail"].lower())


class TestPhase9BackupAndRestore(unittest.TestCase):
    def test_backup_verify_skip_zero_byte_and_isolated_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "source_data"
            backup_root = root / "backups"
            restore_dir = root / "restored_data"

            db_dir = data_dir / "databases"
            ws_dir = db_dir / "workspaces"
            up_dir = data_dir / "uploaded_datasets"
            ws_dir.mkdir(parents=True)
            up_dir.mkdir(parents=True)

            # Create realistic non-empty DBs + empty 0-byte nl_to_sql.db artifact
            (db_dir / "nl_to_sql.db").write_bytes(b"")
            with closing(sqlite3.connect(db_dir / "registry.db")) as conn:
                conn.execute("CREATE TABLE workspaces (workspace_id TEXT PRIMARY KEY, name TEXT)")
                conn.execute("INSERT INTO workspaces VALUES ('ws1', 'Test WS')")
                conn.commit()
            with closing(sqlite3.connect(ws_dir / "ws1.db")) as conn:
                conn.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, amount REAL)")
                conn.execute("INSERT INTO sales VALUES (1, 99.5), (2, 150.0)")
                conn.commit()

            csv_file = up_dir / "sales.csv"
            csv_file.write_text("id,amount\n1,99.5\n2,150.0\n", encoding="utf-8")

            with patch.dict(os.environ, {"FAKE_SECRET_PASSWORD": "must-not-appear-in-snapshot"}):
                backup_dir = backup_restore.create_backup(data_dir, backup_root)

            verification = backup_restore.verify_backup(backup_dir)
            self.assertTrue(verification["ok"], verification["errors"])
            manifest = verification["manifest"]
            self.assertEqual(len(manifest["skipped_empty_artifacts"]), 1)
            self.assertIn("nl_to_sql.db", manifest["skipped_empty_artifacts"][0]["relative_path"])

            # Verify no secret value leaked into config_snapshot.json
            cfg_text = (backup_dir / "config_snapshot.json").read_text(encoding="utf-8")
            self.assertNotIn("must-not-appear-in-snapshot", cfg_text)
            self.assertIn("FAKE_SECRET_PASSWORD", cfg_text)

            # Restore into isolated directory and verify rows match exactly
            res = backup_restore.restore_backup(backup_dir, restore_dir)
            self.assertTrue(res["ok"])
            self.assertEqual(res["restored_upload_files"], 1)
            self.assertFalse((restore_dir / "databases" / "nl_to_sql.db").exists())

            with closing(sqlite3.connect(restore_dir / "databases" / "workspaces" / "ws1.db")) as conn:
                rows = conn.execute("SELECT id, amount FROM sales ORDER BY id").fetchall()
            self.assertEqual(rows, [(1, 99.5), (2, 150.0)])
            self.assertEqual(
                (restore_dir / "uploaded_datasets" / "sales.csv").read_text(encoding="utf-8"),
                csv_file.read_text(encoding="utf-8"),
            )

            # Refuse overwriting non-empty directory without explicit flag
            with self.assertRaises(RuntimeError):
                backup_restore.restore_backup(backup_dir, restore_dir, allow_overwrite=False)


if __name__ == "__main__":
    unittest.main()
