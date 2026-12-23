from __future__ import annotations

import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from database import database_manager
from dataset import uploader
import main
from storage.registry import DatasetRegistry


class _StubLLM:
    def __init__(self, sql: str):
        self.sql = sql
        self.model_name = "stub-lang-override"
        self.last_stats = {"model": self.model_name, "elapsed_s": 0.01}

    def check_status(self, timeout=3.0):
        return {"connected": True, "model_available": True, "model": self.model_name, "error": None}

    def generate_sql(self, prompt: str, **kwargs):
        return self.sql


class TestPhase81LanguageOverrideForwarding(unittest.TestCase):
    """Regression coverage for Phase 8 fix forwarding preferred_language in /messages."""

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
        main.current_database_path = None
        main.current_schema = None
        main.current_schema_profile = None
        main.active_workspace_id = DatasetRegistry.DEFAULT_WORKSPACE_ID
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        main.conversation_manager.clear_history()
        for m in main.conversation_managers.values():
            m.clear_history()

        self.client = TestClient(main.app)
        from tests.auth_test_helper import make_admin_headers
        make_admin_headers(self.client)

        students_csv = (
            "student_id,student_name,department,marks\n"
            "1,Aarav,CSE,88\n"
            "2,Ananya,ECE,92\n"
        ).encode("utf-8")
        up = self.client.post("/upload", files={"file": ("students.csv", io.BytesIO(students_csv), "text/csv")})
        self.assertEqual(up.status_code, 200, up.text)
        self.table_name = up.json()["table_name"]
        self.stub_sql = f"SELECT COUNT(*) AS total FROM {self.table_name};"

    def tearDown(self):
        self.client.close()
        for p in reversed(self.patches):
            p.stop()
        main.current_database_path = None
        main.current_schema = None
        self.tmp_dir.cleanup()

    def _create_conversation(self, preferred_language: str | None = None) -> str:
        payload = {"title": "Lang Override Test"}
        if preferred_language is not None:
            payload["preferred_language"] = preferred_language
        resp = self.client.post("/workspaces/default/conversations", json=payload)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()["conversation"]["conversation_id"]

    def test_request_level_preferred_language_supplied(self):
        cid = self._create_conversation(preferred_language=None)
        with patch.object(main, "qwen_client", _StubLLM(self.stub_sql)):
            resp = self.client.post(
                f"/workspaces/default/conversations/{cid}/messages",
                json={"message": "Count all rows", "expected_revision": 0, "preferred_language": "te"},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertTrue(data["success"], data)
        self.assertEqual(data["detected_language"], "en")
        self.assertEqual(data["response_language"], "te")
        self.assertEqual(data["explanation"]["language"], "te")

    def test_request_level_preferred_language_omitted_uses_detected(self):
        cid = self._create_conversation(preferred_language=None)
        with patch.object(main, "qwen_client", _StubLLM(self.stub_sql)):
            resp = self.client.post(
                f"/workspaces/default/conversations/{cid}/messages",
                json={"message": "Count all rows", "expected_revision": 0},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertTrue(data["success"], data)
        self.assertEqual(data["detected_language"], "en")
        self.assertEqual(data["response_language"], "en")

    def test_conversation_level_preference_retained_without_override(self):
        cid = self._create_conversation(preferred_language="mixed")
        with patch.object(main, "qwen_client", _StubLLM(self.stub_sql)):
            resp = self.client.post(
                f"/workspaces/default/conversations/{cid}/messages",
                json={"message": "Count all rows", "expected_revision": 0},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertTrue(data["success"], data)
        self.assertEqual(data["detected_language"], "en")
        self.assertEqual(data["response_language"], "mixed")

    def test_per_message_override_supersedes_conversation_preference(self):
        cid = self._create_conversation(preferred_language="te")
        with patch.object(main, "qwen_client", _StubLLM(self.stub_sql)):
            resp = self.client.post(
                f"/workspaces/default/conversations/{cid}/messages",
                json={"message": "Count all rows", "expected_revision": 0, "preferred_language": "en"},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertTrue(data["success"], data)
        self.assertEqual(data["detected_language"], "en")
        self.assertEqual(data["response_language"], "en")
        self.assertEqual(data["explanation"]["language"], "en")

    def test_submit_conversation_message_forwards_preferred_language_argument(self):
        cid = self._create_conversation(preferred_language=None)
        captured = {}

        def _spy(query_req, require_explicit_workspace=False):
            captured["preferred_language"] = query_req.preferred_language
            captured["workspace_id"] = query_req.workspace_id
            captured["conversation_id"] = query_req.conversation_id
            return {"success": True, "captured": True}

        with patch.object(main, "_execute_query_pipeline", side_effect=_spy):
            resp = self.client.post(
                f"/workspaces/default/conversations/{cid}/messages",
                json={"message": "Count all rows", "preferred_language": "mixed"},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(captured["preferred_language"], "mixed")
        self.assertEqual(captured["conversation_id"], cid)


if __name__ == "__main__":
    unittest.main()
