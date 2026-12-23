from __future__ import annotations

import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import main
from conversation.dialogue_state import DialogueState, DialogueStateManager
from conversation.ir_updater import ConversationalIRUpdater, FollowUpClassifier
from database import database_manager
from dataset import uploader
from evaluation.evaluator import EvaluationRecord, QueryEvaluator
from explanation.sql_explainer import SQLExplainer
from intelligence.intent_classifier import IntentClassifier
from intelligence.query_ir import QueryIR
from intelligence.query_planner import QueryPlanner
from intelligence.query_understanding import QueryUnderstandingEngine
from intelligence.question_analyzer import QuestionAnalyzer
from intelligence.semantic_linker import SemanticColumnLinker
from language.language_detector import LanguageDetector
from language.localization import (
    localize_clarification,
    localize_error,
    resolve_response_language,
)
from language.multilingual_normalizer import (
    MultilingualNormalizer,
    resolve_bilingual_token,
    strip_telugu_case_suffix,
)
from language.query_processor import QueryProcessor
from llm.prompt_builder import PromptBuilder
from storage.registry import DatasetRegistry
from verification.answer_generator import AnswerGenerator


class FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.num_ctx = 4096
        self.model_name = "fake-qwen-phase7"
        self.last_stats = {
            "model": self.model_name,
            "elapsed_s": 0.01,
            "prompt_eval_count": 110,
            "eval_count": 16,
        }

    def generate(self, prompt: str, max_new_tokens: int = 256) -> str:
        self.calls.append({"prompt": prompt, "max_new_tokens": max_new_tokens})
        if not self.responses:
            raise RuntimeError("FakeLLM exhausted")
        return self.responses.pop(0)

    def generate_sql(self, prompt: str, max_new_tokens: int = 256) -> str:
        return self.generate(prompt, max_new_tokens=max_new_tokens)


STUDENTS_SCHEMA = {
    "students": {
        "columns": [
            {"name": "student_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2, 3]},
            {"name": "name", "type": "TEXT", "sample_values": ["Asha", "Ravi", "Meera"]},
            {"name": "department", "type": "TEXT", "sample_values": ["CSE", "ECE", "MECH"]},
            {"name": "marks", "type": "INTEGER", "sample_values": [88, 92, 74]},
            {"name": "age", "type": "INTEGER", "sample_values": [20, 21, 22]},
        ]
    }
}

CUSTOMERS_ORDERS_SCHEMA = {
    "customers": {
        "columns": [
            {"name": "customer_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2]},
            {"name": "customer_name", "type": "TEXT", "sample_values": ["Ananya", "Kiran"]},
            {"name": "city", "type": "TEXT", "sample_values": ["Visakhapatnam", "Hyderabad", "Vijayawada"]},
            {"name": "email", "type": "TEXT", "sample_values": ["a@example.com"]},
        ]
    },
    "orders": {
        "columns": [
            {"name": "order_id", "type": "INTEGER", "primary_key": True, "sample_values": [101, 102]},
            {"name": "customer_id", "type": "INTEGER", "sample_values": [1, 2]},
            {"name": "total_amount", "type": "REAL", "sample_values": [1500.0, 2500.0]},
            {"name": "order_date", "type": "TEXT", "sample_values": ["2025-02-10"]},
        ]
    },
}

EMPLOYEES_SCHEMA = {
    "employees": {
        "columns": [
            {"name": "emp_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2]},
            {"name": "name", "type": "TEXT", "sample_values": ["Sita", "Arjun"]},
            {"name": "department", "type": "TEXT", "sample_values": ["Engineering", "Sales"]},
            {"name": "salary", "type": "REAL", "sample_values": [70000.0, 90000.0]},
        ]
    }
}

SALES_SCHEMA = {
    "regional_sales": {
        "columns": [
            {"name": "sale_id", "type": "INTEGER", "primary_key": True, "sample_values": [1, 2]},
            {"name": "region", "type": "TEXT", "sample_values": ["South", "North"]},
            {"name": "sales", "type": "REAL", "sample_values": [12000.0, 8000.0]},
        ]
    }
}


def _ir_core_signature(ir: QueryIR) -> dict:
    """Canonical language-independent comparison signature of a QueryIR."""
    def _cond_sig(node):
        if node is None:
            return None
        d = node.to_dict() if hasattr(node, "to_dict") else dict(node)
        if "logical_operator" in d:
            return {
                "op": d["logical_operator"],
                "children": sorted(
                    (_cond_sig(c) for c in d.get("conditions", [])),
                    key=lambda x: json.dumps(x, sort_keys=True),
                ),
            }
        return {
            "table": d.get("table"),
            "column": d.get("column"),
            "op": d.get("operator"),
            "value": d.get("value"),
            "value_end": d.get("value_end"),
            "values": d.get("values"),
        }

    return {
        "primary_intent": ir.primary_intent,
        "required_tables": sorted(ir.required_tables),
        "aggregations": sorted(
            (a.function, a.table, a.column) for a in ir.aggregations
        ),
        "group_by": sorted((g.table, g.column) for g in ir.group_by),
        "having": sorted(
            (h.function, h.table, h.column, h.operator, h.value) for h in ir.having
        ),
        "where": _cond_sig(ir.where),
        "order_by": [(o.table, o.column, o.direction, o.aggregate_function) for o in ir.order_by],
        "limit": ir.limit.limit if ir.limit else None,
        "distinct": ir.distinct,
    }


class TestLanguageDetector(unittest.TestCase):
    def setUp(self):
        self.detector = LanguageDetector()

    def test_detects_english(self):
        res = self.detector.detect("Show students in CSE department with marks above 80.")
        self.assertEqual(res.detected_language, "en")
        self.assertEqual(res.script, "latin")
        self.assertFalse(res.confidence_calibrated)
        self.assertFalse(res.needs_clarification)

    def test_detects_pure_telugu_unicode_even_with_acronyms(self):
        q = "CSE విభాగంలో 80 కంటే ఎక్కువ మార్కులు వచ్చిన విద్యార్థులను చూపించు."
        res = self.detector.detect(q, schema=STUDENTS_SCHEMA)
        self.assertEqual(res.detected_language, "te")
        self.assertEqual(res.script, "telugu")

    def test_detects_mixed_telugu_english(self):
        q = "విశాఖపట్నంలో ఉన్న customers చూపించు."
        res = self.detector.detect(q, schema=CUSTOMERS_ORDERS_SCHEMA)
        self.assertEqual(res.detected_language, "mixed")
        self.assertEqual(res.script, "mixed")

    def test_detects_transliterated_telugu(self):
        q = "CSE vibhagamlo 80 kanna ekkuva markulu vachina vidyarthulani chupinchu."
        res = self.detector.detect(q, schema=STUDENTS_SCHEMA)
        self.assertEqual(res.detected_language, "transliterated_te")
        self.assertTrue(res.transliterated_telugu)

    def test_handles_empty_punctuation_and_unknown(self):
        empty_res = self.detector.detect("   ???  ")
        self.assertEqual(empty_res.detected_language, "unknown")
        self.assertTrue(empty_res.needs_clarification)

        # Unrelated Latin gibberish without English/schema/Telugu signals
        unk = self.detector.detect("xqzv plmkjh wqerty zxcvbnm")
        self.assertEqual(unk.detected_language, "unknown")
        self.assertTrue(unk.needs_clarification)

    def test_normalizes_nfc_zwnj_and_telugu_digits(self):
        q_zwnj = "౮౦\u200c కంటే\u200d ఎక్కువ మార్కులు చూపించు"
        res = self.detector.detect(q_zwnj, schema=STUDENTS_SCHEMA)
        self.assertEqual(res.detected_language, "te")

    def test_short_reply_inherits_conversation_language(self):
        res_en = self.detector.detect("Yes", previous_language="en")
        self.assertEqual(res_en.detected_language, "en")
        self.assertEqual(res_en.context_inherited_from, "en")

        res_tr = self.detector.detect("Yes", previous_language="transliterated_te")
        self.assertEqual(res_tr.detected_language, "transliterated_te")

        res_te = self.detector.detect("అవును", previous_language="en")
        self.assertEqual(res_te.detected_language, "te")


class TestMultilingualNormalizerAndLinking(unittest.TestCase):
    def setUp(self):
        self.normalizer = MultilingualNormalizer()

    def test_telugu_suffix_stripping_and_bilingual_resolution(self):
        stem, suf = strip_telugu_case_suffix("విభాగంలో")
        self.assertEqual(stem, "విభాగం")
        self.assertEqual(suf, "లో")
        self.assertEqual(resolve_bilingual_token("విభాగంలో"), "department")
        self.assertEqual(resolve_bilingual_token("మార్కులు"), "marks")
        self.assertEqual(resolve_bilingual_token("vidyarthulani"), None)  # check exact token forms
        self.assertEqual(resolve_bilingual_token("vidyarthulu"), "students")

    def test_literal_value_preservation_and_city_alias(self):
        res = self.normalizer.normalize(
            "విశాఖపట్నంలో ఉన్న customers చూపించు.",
            schema=CUSTOMERS_ORDERS_SCHEMA,
        )
        self.assertEqual(res.detected_language, "mixed")
        self.assertIn("Visakhapatnam", res.normalized_question)
        self.assertFalse(res.needs_clarification)

    def test_ambiguous_city_alias_requests_clarification(self):
        ambig_schema = {
            "customers": {
                "columns": [
                    {
                        "name": "city",
                        "type": "TEXT",
                        "sample_values": ["Visakhapatnam", "Visakhapatnam Rural", "Hyderabad"],
                    }
                ]
            }
        }
        res = self.normalizer.normalize(
            "విజాగ్ లో ఉన్న కస్టమర్లు చూపించు",
            schema=ambig_schema,
        )
        self.assertTrue(res.needs_clarification)
        self.assertTrue(any("Visakhapatnam" in r for r in res.clarification_reasons))

    def test_bilingual_semantic_linker_and_custom_synonyms(self):
        linker = SemanticColumnLinker(STUDENTS_SCHEMA, custom_synonyms={"vidyarthi": "student"})
        out = linker.link("మార్కులు")
        selected = out["selected_columns"]
        self.assertTrue(any(c["column"] == "marks" for c in selected))

    def test_query_processor_preserves_original_and_multilingual_metadata(self):
        qp = QueryProcessor(
            "CSE విభాగంలో ౮౦ కంటే ఎక్కువ మార్కులు వచ్చిన విద్యార్థులను చూపించు.",
            STUDENTS_SCHEMA,
        )
        out = qp.process()
        self.assertEqual(out["detected_language"], "te")
        self.assertIn("80", out["processed_query"])
        self.assertIn("marks", out["processed_query"])


class TestCrossLanguageQueryIRConvergence(unittest.TestCase):
    """Verify Evaluation Group 1 Examples A-F produce equivalent QueryIR across languages."""

    def _build_ir(self, question: str, schema: dict) -> QueryIR:
        qa = QuestionAnalyzer(schema)
        analysis = qa.analyze(question)
        engine = QueryUnderstandingEngine(schema)
        return engine.build_ir(question, analysis)

    def test_example_a_students_cse_marks_gt_80(self):
        variants = [
            "Show students in CSE department who scored above 80 marks.",
            "CSE విభాగంలో 80 కంటే ఎక్కువ మార్కులు వచ్చిన విద్యార్థులను చూపించు.",
            "CSE department లో 80 కంటే ఎక్కువ marks వచ్చిన students చూపించు.",
            "CSE vibhagamlo 80 kanna ekkuva markulu vachina vidyarthulu chupinchu.",
        ]
        sigs = [_ir_core_signature(self._build_ir(v, STUDENTS_SCHEMA)) for v in variants]
        for s in sigs[1:]:
            self.assertEqual(s["required_tables"], sigs[0]["required_tables"])
            self.assertEqual(s["where"], sigs[0]["where"])

    def test_example_b_customers_visakhapatnam(self):
        variants = [
            "Show customers in Visakhapatnam.",
            "విశాఖపట్నంలో ఉన్న కస్టమర్లను చూపించు.",
            "విశాఖపట్నంలో ఉన్న customers చూపించు.",
            "Visakhapatnam lo unna kustomarlu chupinchu.",
        ]
        sigs = [_ir_core_signature(self._build_ir(v, CUSTOMERS_ORDERS_SCHEMA)) for v in variants]
        for s in sigs[1:]:
            self.assertEqual(s["required_tables"], ["customers"])
            self.assertEqual(s["where"], sigs[0]["where"])

    def test_example_c_average_salary_per_department(self):
        variants = [
            "Show the average salary for each department.",
            "ప్రతి విభాగానికి సగటు జీతం చూపించు.",
            "ప్రతి department కి average salary చూపించు.",
            "prathi vibhagam ki sagatu jeetam chupinchu.",
        ]
        sigs = [_ir_core_signature(self._build_ir(v, EMPLOYEES_SCHEMA)) for v in variants]
        for s in sigs[1:]:
            self.assertEqual(s["aggregations"], [("AVG", "employees", "salary")])
            self.assertEqual(s["group_by"], [("employees", "department")])

    def test_example_d_top_3_students_by_marks(self):
        variants = [
            "Show the top 3 students by marks.",
            "మార్కుల ఆధారంగా మొదటి మూడు విద్యార్థులను చూపించు.",
            "మార్కుల ఆధారంగా top 3 students చూపించు.",
            "markulu adharanga modati moodu vidyarthulu chupinchu.",
        ]
        sigs = [_ir_core_signature(self._build_ir(v, STUDENTS_SCHEMA)) for v in variants]
        for s in sigs[1:]:
            self.assertEqual(s["primary_intent"], "ranking")
            self.assertEqual(s["limit"], 3)
            self.assertTrue(any(o[1] == "marks" and o[2] == "DESC" for o in s["order_by"]))

    def test_example_f_having_regions_sales_gt_10000(self):
        variants = [
            "Show regions where total sales exceeds 10000.",
            "మొత్తం అమ్మకాలు 10000 కంటే ఎక్కువ ఉన్న ప్రాంతాలను చూపించు.",
            "total sales 10000 కంటే ఎక్కువ ఉన్న regions చూపించు.",
            "motham ammakalu 10000 kanna ekkuva unna pranthalu chupinchu.",
        ]
        sigs = [_ir_core_signature(self._build_ir(v, SALES_SCHEMA)) for v in variants]
        for s in sigs[1:]:
            self.assertEqual(s["primary_intent"], "having")
            self.assertEqual(s["group_by"], [("regional_sales", "region")])
            self.assertEqual(s["having"], [("SUM", "regional_sales", "sales", ">", 10000)])


class TestLocalizationPromptAndAnswers(unittest.TestCase):
    def test_response_language_precedence(self):
        self.assertEqual(resolve_response_language("en", "te"), "en")
        self.assertEqual(resolve_response_language("te", "en"), "te")
        self.assertEqual(resolve_response_language(None, "transliterated_te"), "te")
        self.assertEqual(resolve_response_language(None, "mixed"), "mixed")
        self.assertEqual(resolve_response_language(None, "unknown"), "en")

    def test_localized_clarifications_and_errors_preserve_identifiers(self):
        msg = localize_clarification(
            "relationship_confirmation",
            "Do customers.customer_id and orders.customer_id refer to the same entity?",
            language="te",
            details={
                "left_table": "customers",
                "left_column": "customer_id",
                "right_table": "orders",
                "right_column": "customer_id",
            },
        )
        self.assertIn("customers.customer_id", msg)
        self.assertIn("orders.customer_id", msg)
        self.assertRegex(msg, r"[\u0C00-\u0C7F]")

        err = localize_error("execution_timeout", "Timeout occurred", language="te")
        self.assertRegex(err, r"[\u0C00-\u0C7F]")

    def test_answer_generator_and_sql_explainer_localize_cleanly(self):
        exec_res = {"success": True, "columns": ["name", "marks"], "rows": [{"name": "Asha", "marks": 91}], "row_count": 1}
        ans_te = AnswerGenerator().generate("Q", exec_res, {"verified": True, "status": "ok"}, language="te")
        self.assertTrue(ans_te["success"])
        self.assertEqual(ans_te["language"], "te")
        self.assertRegex(ans_te["answer"], r"[\u0C00-\u0C7F]")

        exp_te = SQLExplainer("SELECT name, marks FROM students WHERE marks > 80", language="te").explain()
        self.assertTrue(exp_te["success"])
        self.assertIn("students", exp_te["explanation"])
        self.assertIn("marks > 80", exp_te["explanation"])

    def test_prompt_builder_includes_language_metadata_within_budget(self):
        pb = PromptBuilder(
            raw_schema=STUDENTS_SCHEMA,
            current_question="CSE విభాగంలో 80 కంటే ఎక్కువ మార్కులు చూపించు.",
            normalized_question="show students in department CSE with marks greater than 80",
            detected_language="te",
            model_context_window=4096,
            max_output_tokens=256,
        )
        prompt = pb.build_prompt()
        self.assertIn("SOURCE_LANGUAGE: te", prompt)
        self.assertIn("NORMALIZED_QUERY:", prompt)
        self.assertIn("never translate identifiers", prompt)
        self.assertLessEqual(pb.last_prompt_stats["estimated_tokens"], 4096 - 256)


class TestMultilingualConversationsAndRegistry(unittest.TestCase):
    def test_followup_classifier_and_ir_updater_telugu_and_translit(self):
        prev_ir = QueryIR(
            original_question="Show students in CSE department.",
            normalized_question="Show students in CSE department.",
            primary_intent="filter",
            required_tables=["students"],
        )
        state = DialogueState(
            conversation_id="conv_1",
            workspace_id="default",
            current_revision=1,
            last_successful_question="Show students in CSE department.",
            last_successful_query_ir=prev_ir,
            last_successful_sql="SELECT * FROM students WHERE department = 'CSE'",
            last_detected_language="te",
        )
        fc_count = FollowUpClassifier.classify("వాళ్ళలో ఎంత మంది ఉన్నారు?", state, STUDENTS_SCHEMA)
        self.assertTrue(fc_count["is_follow_up"])

        fc_reset = FollowUpClassifier.classify("మొదటి నుండి ప్రారంభించు", state, STUDENTS_SCHEMA)
        self.assertFalse(fc_reset["is_follow_up"])
        self.assertEqual(fc_reset["classification"], "reset")

        # Update IR via Telugu follow-up
        updater = ConversationalIRUpdater(STUDENTS_SCHEMA)
        upd = updater.apply_follow_up("వాళ్ళ సగటు మార్కులు ఎంత?", prev_ir)
        self.assertFalse(upd["needs_clarification"])
        self.assertEqual(upd["updated_ir"].aggregations[0].function, "AVG")
        self.assertEqual(upd["updated_ir"].aggregations[0].column, "marks")

    def test_registry_idempotent_language_migration_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "registry.db"
            # Simulate a pre-Phase-7 SQLite database missing preferred_language / source_language
            conn = sqlite3.connect(str(reg_path))
            conn.executescript("""
                CREATE TABLE workspaces (
                    workspace_id VARCHAR(64) PRIMARY KEY,
                    name VARCHAR(128) NOT NULL,
                    database_path TEXT NOT NULL,
                    created_at VARCHAR(64) NOT NULL,
                    updated_at VARCHAR(64) NOT NULL,
                    status VARCHAR(32) NOT NULL
                );
                CREATE TABLE conversations (
                    conversation_id VARCHAR(64) PRIMARY KEY,
                    workspace_id VARCHAR(64) NOT NULL,
                    title TEXT NOT NULL,
                    created_at VARCHAR(64) NOT NULL,
                    updated_at VARCHAR(64) NOT NULL,
                    last_activity_at VARCHAR(64) NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    current_revision INTEGER NOT NULL,
                    schema_fingerprint VARCHAR(64) NOT NULL,
                    relationship_graph_fingerprint VARCHAR(64) NOT NULL
                );
                CREATE TABLE conversation_messages (
                    message_id VARCHAR(64) PRIMARY KEY,
                    conversation_id VARCHAR(64) NOT NULL,
                    workspace_id VARCHAR(64) NOT NULL,
                    sequence_number INTEGER NOT NULL,
                    role VARCHAR(32) NOT NULL,
                    original_message TEXT NOT NULL,
                    normalized_message TEXT,
                    timestamp VARCHAR(64) NOT NULL,
                    query_revision INTEGER NOT NULL,
                    processing_status VARCHAR(32) NOT NULL,
                    clarification_status VARCHAR(64),
                    generated_sql TEXT,
                    result_metadata_json TEXT,
                    error_info_json TEXT,
                    idempotency_key VARCHAR(128)
                );
            """)
            conn.commit()
            conn.close()

            reg = DatasetRegistry(registry_path=reg_path)
            reg.initialize()
            reg.create_workspace("ws_test", workspace_id="ws_test")
            conv = reg.create_conversation("ws_test", title="Telugu test", preferred_language="te")
            self.assertEqual(conv["preferred_language"], "te")

            turned = reg.record_conversation_turn(
                conversation_id=conv["conversation_id"],
                workspace_id="ws_test",
                user_message="విద్యార్థులను చూపించు",
                normalized_message="show students",
                assistant_message="3 పంక్తులు",
                generated_sql="SELECT * FROM students",
                source_language="te",
            )
            self.assertEqual(turned["last_detected_language"], "te")
            self.assertEqual(turned["messages"][0]["source_language"], "te")


class TestPhase7APIEndToEnd(unittest.TestCase):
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

    def tearDown(self):
        self.client.close()
        for p in reversed(self.patches):
            p.stop()
        main.current_database_path = None
        main.current_schema = None
        self.tmp_dir.cleanup()

    def _upload_students_csv(self) -> str:
        csv_bytes = (
            "student_id,name,department,marks,age\n"
            "1,Asha,CSE,91,20\n"
            "2,Ravi,CSE,84,21\n"
            "3,Kiran,CSE,72,21\n"
            "4,Meera,ECE,89,20\n"
        ).encode("utf-8")
        resp = self.client.post(
            "/upload",
            files={"file": ("students.csv", io.BytesIO(csv_bytes), "text/csv")},
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()["table_name"]

    def test_end_to_end_telugu_query_and_english_override(self):
        tbl = self._upload_students_csv()
        fake_llm = FakeLLM([
            f"SELECT student_id, name, department, marks, age FROM {tbl} WHERE department = 'CSE' AND marks > 80",
            f"SELECT student_id, name, department, marks, age FROM {tbl} WHERE department = 'CSE' AND marks > 80",
        ])
        with patch.object(main, "qwen_client", fake_llm):
            r_te = self.client.post(
                "/query",
                json={"query": "CSE విభాగంలో 80 కంటే ఎక్కువ మార్కులు వచ్చిన విద్యార్థులను చూపించు."},
            )
            self.assertEqual(r_te.status_code, 200)
            body_te = r_te.json()
            self.assertTrue(body_te["success"], body_te)
            self.assertEqual(body_te["detected_language"], "te")
            self.assertEqual(body_te["response_language"], "te")
            self.assertEqual(body_te["result"]["row_count"], 2)
            self.assertRegex(body_te["explanation"]["explanation"], r"[\u0C00-\u0C7F]")
            self.assertRegex(body_te["answer"]["answer"], r"[\u0C00-\u0C7F]")

            # Preferred response language override (Telugu query -> English response)
            r_en = self.client.post(
                "/query",
                json={
                    "query": "CSE విభాగంలో 80 కంటే ఎక్కువ మార్కులు వచ్చిన విద్యార్థులను చూపించు.",
                    "preferred_language": "en",
                },
            )
            self.assertEqual(r_en.status_code, 200)
            body_en = r_en.json()
            self.assertTrue(body_en["success"])
            self.assertEqual(body_en["detected_language"], "te")
            self.assertEqual(body_en["response_language"], "en")
            self.assertNotRegex(body_en["answer"]["answer"], r"[\u0C00-\u0C7F]")

    def test_security_gate_blocks_destructive_sql_for_telugu_prompt(self):
        tbl = self._upload_students_csv()
        fake_llm = FakeLLM([
            f"DROP TABLE {tbl};",
            f"DELETE FROM {tbl};",
        ])
        with patch.object(main, "qwen_client", fake_llm):
            resp = self.client.post(
                "/query",
                json={"query": "విద్యార్థుల టేబుల్‌ను తొలగించు"},
            )
            body = resp.json()
            self.assertFalse(body["success"])
            self.assertNotIn(resp.status_code, (500,))

    def test_multilingual_conversation_api_flow(self):
        tbl = self._upload_students_csv()
        fake_llm = FakeLLM([
            f"SELECT student_id, name, department, marks, age FROM {tbl} WHERE department = 'CSE'",
            f"SELECT COUNT(*) AS count_val FROM {tbl} WHERE department = 'CSE'",
        ])
        with patch.object(main, "qwen_client", fake_llm):
            c_resp = self.client.post("/workspaces/default/conversations", json={"title": "ML Conv"})
            self.assertEqual(c_resp.status_code, 200)
            cid = c_resp.json()["conversation"]["conversation_id"]

            m1 = self.client.post(
                f"/workspaces/default/conversations/{cid}/messages",
                json={"message": "CSE విభాగంలో విద్యార్థులను చూపించు"},
            )
            self.assertEqual(m1.status_code, 200)
            self.assertTrue(m1.json()["success"], m1.json())
            self.assertEqual(m1.json()["detected_language"], "te")

            m2 = self.client.post(
                f"/workspaces/default/conversations/{cid}/messages",
                json={"message": "వాళ్ళలో ఎంత మంది ఉన్నారు?", "expected_revision": 1},
            )
            self.assertEqual(m2.status_code, 200)
            b2 = m2.json()
            self.assertTrue(b2["success"], b2)
            self.assertTrue(b2["is_follow_up"])
            self.assertEqual(b2["result"]["rows"][0]["count_val"], 3)


class TestMultilingualDatasetAndEvaluator(unittest.TestCase):
    def test_jsonl_dataset_integrity_and_splits(self):
        ds_path = BACKEND_ROOT / "evaluation" / "datasets" / "english_telugu_nl2sql.jsonl"
        self.assertTrue(ds_path.exists())
        rows = [json.loads(line) for line in ds_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertGreaterEqual(len(rows), 400)
        intents = {r["intent_id"] for r in rows}
        self.assertGreaterEqual(len(intents), 100)
        dev_intents = {r["intent_id"] for r in rows if r["split"] == "dev"}
        test_intents = {r["intent_id"] for r in rows if r["split"] == "test"}
        self.assertTrue(dev_intents and test_intents)
        self.assertEqual(len(dev_intents.intersection(test_intents)), 0)
        self.assertTrue(all(r["validation_status"] == "unvalidated" for r in rows))

    def test_evaluator_separates_modes_and_reports_multilingual_macro(self):
        ev = QueryEvaluator()
        ev.add_record(EvaluationRecord(
            question="Q1", mode="live_qwen", language="en", expected_language="en",
            detected_language="en", ir_equivalent=True, sql_valid=True, execution_ok=True,
            execution_accurate=True, preprocessing_latency_s=0.01, inference_s=2.0, total_latency_s=2.1,
        ))
        ev.add_record(EvaluationRecord(
            question="Q1_te", mode="live_qwen", language="te", expected_language="te",
            detected_language="te", ir_equivalent=True, sql_valid=True, execution_ok=True,
            execution_accurate=False, preprocessing_latency_s=0.02, inference_s=2.2, total_latency_s=2.3,
        ))
        ev.add_record(EvaluationRecord(
            question="Q_fake", mode="fakellm", language="te", expected_language="te",
            detected_language="te", ir_equivalent=True, sql_valid=True, execution_ok=True,
            execution_accurate=True,
        ))
        live_summary = ev.summarize(mode="live_qwen")
        self.assertEqual(live_summary["count"], 2)
        self.assertEqual(live_summary["multilingual"]["macro_avg_execution_accuracy"], 0.5)
        self.assertEqual(live_summary["multilingual"]["macro_avg_detection_accuracy"], 1.0)


if __name__ == "__main__":
    unittest.main()
