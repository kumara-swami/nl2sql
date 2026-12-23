from __future__ import annotations

from contextlib import closing
import io
import sqlite3
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import openpyxl
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main
from database import database_manager
from dataset import uploader
from dataset.column_normalizer import normalize_columns
from dataset.config import DatasetConfig
from dataset.processor import process_dataset
from dataset.validator import DatasetValidationError, validate_uploaded_file_content
from sql.sql_validation_gate import SQLValidationGate
from sql.sql_validator import SQLValidator
from storage.registry import (
    CrossWorkspaceAccessError,
    DatasetRegistry,
    WorkspaceRecoveryError,
)
from storage.schema_recovery import recover_workspace_state


class _DeterministicFakeLLM:
    model_name = "fake-qwen-phase2"
    num_ctx = 4096
    last_stats = {"model": "fake-qwen-phase2", "elapsed_s": 0.01, "prompt_eval_count": 50, "eval_count": 12}

    def __init__(self, sql_response: str):
        self.sql_response = sql_response

    def check_status(self):
        return {"available": True, "model": self.model_name}

    def generate(self, prompt: str, max_new_tokens: int = 256, temperature: float = 0.0) -> str:
        return self.sql_response

    def generate_sql(self, prompt: str, max_new_tokens: int = 256, temperature: float = 0.0) -> str:
        return self.sql_response


def _build_xlsx_bytes(sheets: dict[str, list[list[object]]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        if first:
            ws = wb.active
            ws.title = name
            first = False
        else:
            ws = wb.create_sheet(title=name)
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _biff_record(rec_id: int, payload: bytes = b"") -> bytes:
    return struct.pack("<HH", rec_id, len(payload)) + payload


def _build_minimal_xls_bytes(
    headers: list[str],
    rows: list[list[object]],
    sheet_name: str = "Sheet1",
) -> bytes:
    """Construct a valid legacy BIFF8 .xls binary inside an OLE2 container."""
    bof_glob = _biff_record(0x0809, struct.pack("<HHHHHH", 0x0600, 0x0005, 0x0DBB, 0x07CC, 0, 0))
    codepage = _biff_record(0x0042, struct.pack("<H", 1200))
    sheet_bof = _biff_record(0x0809, struct.pack("<HHHHHH", 0x0600, 0x0010, 0x0DBB, 0x07CC, 0, 0))

    cells = b""
    all_rows = [headers] + rows
    for r_idx, row in enumerate(all_rows):
        for c_idx, val in enumerate(row):
            if val is None:
                continue
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells += _biff_record(0x0203, struct.pack("<HHHd", r_idx, c_idx, 0, float(val)))
            else:
                text_val = str(val)
                u16 = text_val.encode("utf-16-le")
                cells += _biff_record(
                    0x0204,
                    struct.pack("<HHHHB", r_idx, c_idx, 0, len(text_val), 1) + u16,
                )

    dims = _biff_record(0x0200, struct.pack("<IIHHH", 0, len(all_rows), 0, len(headers), 0))
    sheet_stream = sheet_bof + dims + cells + _biff_record(0x000A)

    bs_name = sheet_name.encode("latin-1")
    bs_rec_len = 8 + len(bs_name)
    glob_head = bof_glob + codepage
    glob_tail = _biff_record(0x000A)
    offset = len(glob_head) + 4 + bs_rec_len + len(glob_tail)
    bs = _biff_record(0x0085, struct.pack("<IHBB", offset, 0, len(bs_name), 0) + bs_name)

    biff_stream = (glob_head + bs + glob_tail + sheet_stream).ljust(4096, b"\x00")
    pad_len = ((len(biff_stream) + 511) // 512) * 512
    padded = biff_stream.ljust(pad_len, b"\x00")
    n_data_sec = pad_len // 512

    fat = bytearray(b"\xff" * 512)
    struct.pack_into("<I", fat, 0, 0xFFFFFFFD)
    struct.pack_into("<I", fat, 4, 0xFFFFFFFE)
    for i in range(n_data_sec):
        nxt = (2 + i + 1) if (i + 1 < n_data_sec) else 0xFFFFFFFE
        struct.pack_into("<I", fat, (2 + i) * 4, nxt)

    def _dir_entry(name: str, obj_type: int, child: int = -1, start_sec: int = 0xFFFFFFFE, size: int = 0) -> bytes:
        entry = bytearray(128)
        nb = (name + "\x00").encode("utf-16-le")
        entry[: len(nb)] = nb
        struct.pack_into("<HBB", entry, 64, len(nb), obj_type, 1)
        struct.pack_into("<iii", entry, 68, -1, -1, child)
        struct.pack_into("<IQ", entry, 116, start_sec, size)
        return bytes(entry)

    dir_sec = _dir_entry("Root Entry", 5, child=1) + _dir_entry("Workbook", 2, start_sec=2, size=len(biff_stream)) + (b"\x00" * 256)
    hdr = bytearray(512)
    hdr[0:8] = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
    struct.pack_into("<HHHHHHHH", hdr, 24, 0x003E, 0x0003, 0xFFFE, 9, 6, 0, 0, 0)
    struct.pack_into("<IiIIII", hdr, 44, 1, 1, 0, 4096, 0xFFFFFFFE, 0)
    hdr[76 : 76 + 4 * 109] = b"\xff" * (4 * 109)
    struct.pack_into("<I", hdr, 76, 0)
    return bytes(hdr) + bytes(fat) + dir_sec + padded


class _IsolatedBackendMixin:
    def _setup_isolated_env(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmpdir.name)
        self.db_dir = self.tmp_root / "databases"
        self.upload_dir = self.tmp_root / "uploaded_datasets"
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)

        self._orig_db_dir = database_manager.DATABASE_DIRECTORY
        self._orig_db_path = database_manager.DATABASE_PATH
        self._orig_upload_dir = uploader.UPLOAD_DIRECTORY
        self._orig_ws_id = main.active_workspace_id
        self._orig_cur_db = main.current_database_path
        self._orig_cur_schema = main.current_schema
        self._orig_cur_profile = main.current_schema_profile
        self._orig_qwen = main.qwen_client

        database_manager.DATABASE_DIRECTORY = self.db_dir
        database_manager.DATABASE_PATH = self.db_dir / "nl_to_sql.db"
        uploader.UPLOAD_DIRECTORY = self.upload_dir
        main.active_workspace_id = DatasetRegistry.DEFAULT_WORKSPACE_ID
        main.current_database_path = None
        main.current_schema = None
        main.current_schema_profile = None
        main.conversation_manager.history.clear()
        main.conversation_managers.clear()
        main.conversation_managers[DatasetRegistry.DEFAULT_WORKSPACE_ID] = main.conversation_manager
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()

        self.client = TestClient(main.app)
        from tests.auth_test_helper import make_admin_headers
        make_admin_headers(self.client)

    def _teardown_isolated_env(self):
        main.qwen_client = self._orig_qwen
        main.active_workspace_id = self._orig_ws_id
        main.current_database_path = self._orig_cur_db
        main.current_schema = self._orig_cur_schema
        main.current_schema_profile = self._orig_cur_profile
        main.conversation_manager.history.clear()
        main.conversation_managers.clear()
        main.conversation_managers[DatasetRegistry.DEFAULT_WORKSPACE_ID] = main.conversation_manager
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        database_manager.DATABASE_DIRECTORY = self._orig_db_dir
        database_manager.DATABASE_PATH = self._orig_db_path
        uploader.UPLOAD_DIRECTORY = self._orig_upload_dir
        self._tmpdir.cleanup()


class Phase2FileValidationTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_01_valid_csv_passes_validation(self):
        p = self.tmp / "valid.csv"
        p.write_text("id,name\n1,Alice\n2,Bob\n", encoding="utf-8")
        info = validate_uploaded_file_content(p, "valid.csv")
        self.assertEqual(info["file_format"], "csv")
        self.assertEqual(info["row_count"], 2)

    def test_02_valid_xlsx_passes_validation(self):
        p = self.tmp / "valid.xlsx"
        p.write_bytes(_build_xlsx_bytes({"Data": [["id", "name"], [1, "Alice"]]}))
        info = validate_uploaded_file_content(p, "valid.xlsx")
        self.assertEqual(info["file_format"], "xlsx")
        self.assertEqual(info["selected_sheet"], "Data")

    def test_03_valid_xls_passes_validation(self):
        p = self.tmp / "valid.xls"
        p.write_bytes(_build_minimal_xls_bytes(["id", "name"], [[1, "Alice"], [2, "Bob"]]))
        info = validate_uploaded_file_content(p, "valid.xls")
        self.assertEqual(info["file_format"], "xls")
        self.assertEqual(info["row_count"], 2)

    def test_04_text_file_renamed_to_xlsx_rejected(self):
        p = self.tmp / "fake.xlsx"
        p.write_text("id,name\n1,Alice\n", encoding="utf-8")
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p, "fake.xlsx")

    def test_05_arbitrary_zip_renamed_to_xlsx_rejected(self):
        p = self.tmp / "archive.xlsx"
        with zipfile.ZipFile(p, "w") as zf:
            zf.writestr("hello.txt", "not a workbook")
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p, "archive.xlsx")

    def test_06_empty_file_rejected(self):
        p = self.tmp / "empty.csv"
        p.write_bytes(b"")
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p, "empty.csv")

    def test_07_oversized_file_rejected(self):
        p = self.tmp / "big.csv"
        p.write_text("id,name\n" + ("1,Alice\n" * 50), encoding="utf-8")
        cfg = DatasetConfig(max_upload_bytes=128)
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p, "big.csv", config=cfg)

    def test_08_unsupported_extension_rejected(self):
        p = self.tmp / "script.json"
        p.write_text('{"a": 1}', encoding="utf-8")
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p, "script.json")

    def test_09_malformed_csv_jagged_rows_rejected(self):
        p = self.tmp / "jagged.csv"
        p.write_text("id,name,age\n1,Alice,22\n2,Bob\n", encoding="utf-8")
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p, "jagged.csv")

    def test_10_invalid_excel_sheet_selection_rejected(self):
        p = self.tmp / "multi.xlsx"
        p.write_bytes(_build_xlsx_bytes({"Users": [["id"], [1]], "Orders": [["oid"], [10]]}))
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p, "multi.xlsx", sheet_name="MissingSheet")


class Phase2DatasetProcessingTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_11_utf8_and_utf8_sig_csv(self):
        p = self.tmp / "bom.csv"
        p.write_bytes(b"\xef\xbb\xbfid,city\n1,Guntur\n2,\xc3\xa9clair\n")
        df, info = process_dataset(str(p), ".csv", original_filename="bom.csv")
        self.assertEqual(list(df.columns), ["id", "city"])
        self.assertEqual(info["rows"], 2)

    def test_12_delimiter_variation(self):
        p = self.tmp / "semi.csv"
        p.write_text("id;name;score\n1;Ravi;90\n2;Priya;95\n", encoding="utf-8")
        df, info = process_dataset(str(p), ".csv", original_filename="semi.csv")
        self.assertEqual(list(df.columns), ["id", "name", "score"])
        self.assertEqual(info["rows"], 2)

    def test_13_embedded_commas_and_newlines_in_quoted_csv(self):
        p = self.tmp / "quoted.csv"
        p.write_text('id,notes\n1,"Line1, partA\nLine2"\n2,"Simple"\n', encoding="utf-8")
        df, info = process_dataset(str(p), ".csv", original_filename="quoted.csv")
        self.assertEqual(info["rows"], 2)
        self.assertIn("Line2", df.iloc[0]["notes"])

    def test_14_excel_specific_sheet_selection(self):
        p = self.tmp / "sheets.xlsx"
        p.write_bytes(_build_xlsx_bytes({
            "Summary": [["metric", "val"], ["total", 10]],
            "Students": [["id", "name"], [1, "Kiran"], [2, "Sneha"]],
        }))
        df, info = process_dataset(str(p), ".xlsx", sheet_name="Students", original_filename="sheets.xlsx")
        self.assertEqual(info["selected_sheet"], "Students")
        self.assertEqual(info["available_sheets"], ["Summary", "Students"])
        self.assertEqual(list(df.columns), ["id", "name"])
        self.assertEqual(len(df), 2)

    def test_15_duplicate_column_names_deterministic(self):
        sql_cols, mapping = normalize_columns(["Student Name", "Student Name", "Marks"])
        self.assertEqual(sql_cols, ["student_name", "student_name_2", "Marks"])
        self.assertTrue(mapping[1]["was_renamed"])
        self.assertEqual(mapping[1]["original_name"], "Student Name")

    def test_16_case_insensitive_duplicate_columns(self):
        sql_cols, _ = normalize_columns(["Name", "name", "NAME"])
        self.assertEqual(sql_cols, ["name", "name_2", "name_3"])

    def test_17_empty_column_headers(self):
        sql_cols, mapping = normalize_columns(["id", "", "  ", "score"])
        self.assertEqual(sql_cols, ["id", "column_2", "column_3", "score"])
        self.assertEqual(mapping[1]["rename_reason"], "empty_header")

    def test_18_reserved_sql_keywords_as_column_names(self):
        sql_cols, mapping = normalize_columns(["select", "from", "order", "name"])
        self.assertEqual(sql_cols, ["select_col", "from_col", "order_col", "name"])
        self.assertEqual(mapping[0]["rename_reason"], "reserved_keyword")

    def test_19_missing_values_preserved_as_null_without_imputation(self):
        p = self.tmp / "nulls.csv"
        p.write_text("id,age,dept\n1,20,CSE\n2,,ECE\n3,  ,\n", encoding="utf-8")
        df, info = process_dataset(str(p), ".csv", original_filename="nulls.csv")
        self.assertEqual(len(df), 3)
        self.assertEqual(info["missing_values"]["age"], 2)
        self.assertEqual(info["missing_values"]["dept"], 1)
        self.assertIn("NULL", info["missing_value_policy"])

    def test_20_excessive_row_col_and_sheet_limits_rejected(self):
        p_rows = self.tmp / "rows.csv"
        p_rows.write_text("id\n1\n2\n3\n4\n", encoding="utf-8")
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p_rows, "rows.csv", config=DatasetConfig(max_rows=3))

        p_cols = self.tmp / "cols.csv"
        p_cols.write_text("a,b,c,d\n1,2,3,4\n", encoding="utf-8")
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p_cols, "cols.csv", config=DatasetConfig(max_columns=3))

        p_sheets = self.tmp / "sheets.xlsx"
        p_sheets.write_bytes(_build_xlsx_bytes({"S1": [["a"], [1]], "S2": [["a"], [2]], "S3": [["a"], [3]]}))
        with self.assertRaises(DatasetValidationError):
            validate_uploaded_file_content(p_sheets, "sheets.xlsx", config=DatasetConfig(max_sheets=2))

    def test_21_dataset_profiling_metadata_complete(self):
        p = self.tmp / "prof.csv"
        p.write_text("id,dept\n1,CSE\n1,CSE\n2,\n", encoding="utf-8")
        _, info = process_dataset(str(p), ".csv", original_filename="prof.csv")
        for key in (
            "rows", "columns", "column_names", "original_column_names",
            "column_mapping", "data_types", "missing_values", "duplicate_rows",
            "completely_empty_rows", "unique_value_estimates", "sample_values",
            "missing_value_policy",
        ):
            self.assertIn(key, info)
        self.assertEqual(info["duplicate_rows"], 1)


class Phase2DatabaseManagementTests(unittest.TestCase, _IsolatedBackendMixin):
    def setUp(self):
        self._setup_isolated_env()

    def tearDown(self):
        self._teardown_isolated_env()

    def test_22_table_creation_from_csv(self):
        resp = self.client.post("/upload", files={"file": ("students.csv", b"id,name\n1,Ravi\n2,Priya\n", "text/csv")})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["table_name"], "dataset")
        self.assertIn("dataset_id", data)

    def test_23_table_creation_from_xlsx(self):
        xlsx_bytes = _build_xlsx_bytes({"SheetA": [["id", "dept"], [1, "CSE"], [2, "ECE"]]})
        resp = self.client.post(
            "/upload",
            files={"file": ("depts.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["file_format"], "xlsx")
        self.assertEqual(resp.json()["selected_sheet"], "SheetA")

    def test_24_table_creation_from_xls(self):
        xls_bytes = _build_minimal_xls_bytes(["emp_id", "role"], [[10, "Analyst"], [11, "Lead"]])
        resp = self.client.post(
            "/upload",
            files={"file": ("staff.xls", xls_bytes, "application/vnd.ms-excel")},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["file_format"], "xls")
        self.assertEqual(resp.json()["dataset"]["rows"], 2)

    def test_25_multiple_uploads_do_not_overwrite_existing_tables(self):
        r1 = self.client.post("/upload", files={"file": ("customers.csv", b"cid,cname\n1,A\n", "text/csv")})
        r2 = self.client.post("/upload", files={"file": ("orders.csv", b"oid,cid,amount\n100,1,50\n", "text/csv")})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        t1 = r1.json()["table_name"]
        t2 = r2.json()["table_name"]
        self.assertNotEqual(t1, t2)
        schema_resp = self.client.get("/schema").json()
        self.assertIn(t1, schema_resp["tables"])
        self.assertIn(t2, schema_resp["tables"])

    def test_26_unsafe_original_filenames_produce_safe_storage_and_table_names(self):
        # Phase 9 strictly rejects parent-directory traversal attempts with HTTP 400.
        trav1 = self.client.post("/upload", files={"file": ("../123;DROP TABLE x;--.csv", b"id,val\n1,ok\n", "text/csv")})
        self.assertEqual(trav1.status_code, 400)
        trav2 = self.client.post("/upload", files={"file": ("../../select from where!.csv", b"id,val\n2,ok\n", "text/csv")})
        self.assertEqual(trav2.status_code, 400)

        # Unsafe punctuation without traversal is sanitized cleanly to safe storage & SQL names.
        r1 = self.client.post("/upload", files={"file": ("123;DROP TABLE x;--.csv", b"id,val\n1,ok\n", "text/csv")})
        self.assertEqual(r1.status_code, 200)
        data1 = r1.json()
        stored_path = Path(data1["stored_path"])
        self.assertEqual(stored_path.parent.resolve(), self.upload_dir.resolve())
        r2 = self.client.post("/upload", files={"file": ("select from where!.csv", b"id,val\n2,ok\n", "text/csv")})
        self.assertEqual(r2.status_code, 200)
        tbl2 = r2.json()["table_name"]
        self.assertTrue(tbl2.isidentifier() or tbl2.replace("_", "").isalnum())
        self.assertNotIn(";", tbl2)

    def test_27_failed_upload_rollback_cleans_up_files_and_tables(self):
        bad_bytes = b"not a valid zip or workbook"
        resp = self.client.post(
            "/upload",
            files={"file": ("corrupt.xlsx", bad_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(list(self.upload_dir.iterdir()), [])
        self.assertEqual(main.dataset_registry.list_datasets("default"), [])

        # Simulate DB failure on 2nd file in multi-upload to verify full rollback.
        with patch("main.add_dataset_table", side_effect=RuntimeError("Injected DB write failure")):
            multi_resp = self.client.post(
                "/upload-multiple",
                files=[
                    ("files", ("first.csv", b"id,v\n1,a\n", "text/csv")),
                    ("files", ("second.csv", b"id,v\n2,b\n", "text/csv")),
                ],
            )
        self.assertEqual(multi_resp.status_code, 500)
        self.assertEqual(list(self.upload_dir.iterdir()), [])
        self.assertEqual(main.dataset_registry.list_datasets("default"), [])

    def test_28_schema_extraction_with_normalized_duplicate_and_empty_columns(self):
        csv_data = b"Student Name,Student Name,,Marks\nRavi,Ravi2,note,88\n"
        resp = self.client.post("/upload", files={"file": ("dup_cols.csv", csv_data, "text/csv")})
        self.assertEqual(resp.status_code, 200)
        schema_resp = self.client.get("/schema").json()
        cols = [c["name"] for c in schema_resp["schema"]["dataset"]["columns"]]
        self.assertEqual(cols, ["student_name", "student_name_2", "column_3", "Marks"])

    def test_29_sqlglot_validator_resolves_normalized_columns(self):
        csv_data = b"Name,name,select\nAlice,A,10\n"
        resp = self.client.post("/upload", files={"file": ("norm.csv", csv_data, "text/csv")})
        self.assertEqual(resp.status_code, 200)
        schema = self.client.get("/schema").json()["schema"]
        gate = SQLValidationGate(schema)
        ok_res = gate.validate("SELECT name, name_2, select_col FROM dataset")
        self.assertTrue(ok_res["valid"], ok_res)
        bad_res = gate.validate("SELECT nonexistent FROM dataset")
        self.assertFalse(bad_res["valid"])

    def test_30_registry_records_complete_metadata(self):
        xlsx = _build_xlsx_bytes({"SheetOne": [["Col A", "Col A"], [1, 2]]})
        resp = self.client.post("/upload", files={"file": ("meta.xlsx", xlsx, "application/octet-stream")})
        self.assertEqual(resp.status_code, 200)
        ds_id = resp.json()["dataset_id"]
        ds_detail = self.client.get(f"/datasets/{ds_id}").json()["dataset"]
        for field in (
            "dataset_id", "workspace_id", "original_filename", "stored_path",
            "file_format", "table_name", "row_count", "column_count",
            "selected_sheet", "column_mapping", "profile", "uploaded_at", "status",
        ):
            self.assertIn(field, ds_detail)
        self.assertEqual(ds_detail["selected_sheet"], "SheetOne")

    def test_31_soft_delete_excludes_table_and_blocks_query_preserving_physical_data(self):
        r = self.client.post("/upload", files={"file": ("p.csv", b"id,name\n1,Ravi\n", "text/csv")})
        ds_id = r.json()["dataset_id"]
        tbl = r.json()["table_name"]
        del_resp = self.client.delete(f"/datasets/{ds_id}")
        self.assertEqual(del_resp.status_code, 200)
        self.assertEqual(del_resp.json()["dataset"]["status"], "deleted")

        # Schema and active list exclude it, while physical table remains in SQLite.
        self.assertEqual(self.client.get("/datasets").json()["count"], 0)
        self.assertEqual(self.client.get("/schema").status_code, 404)
        with closing(sqlite3.connect(self.db_dir / "nl_to_sql.db")) as conn:
            cnt = conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
        self.assertEqual(cnt, 1)

        # Query is blocked cleanly.
        main.qwen_client = _DeterministicFakeLLM("SELECT id, name FROM dataset")
        q_resp = self.client.post("/query", json={"query": "Show all rows"})
        self.assertEqual(q_resp.status_code, 400)

    def test_32_dataset_restore_recovers_schema_and_queries(self):
        r = self.client.post("/upload", files={"file": ("p.csv", b"id,name\n1,Ravi\n", "text/csv")})
        ds_id = r.json()["dataset_id"]
        self.client.delete(f"/datasets/{ds_id}")
        res_resp = self.client.post(f"/datasets/{ds_id}/restore")
        self.assertEqual(res_resp.status_code, 200)
        self.assertEqual(res_resp.json()["dataset"]["status"], "active")
        self.assertEqual(self.client.get("/schema").status_code, 200)
        main.qwen_client = _DeterministicFakeLLM("SELECT id, name FROM dataset")
        q_resp = self.client.post("/query", json={"query": "Show all rows"})
        self.assertEqual(q_resp.status_code, 200)
        self.assertTrue(q_resp.json()["success"])


class Phase2WorkspaceIsolationTests(unittest.TestCase, _IsolatedBackendMixin):
    def setUp(self):
        self._setup_isolated_env()

    def tearDown(self):
        self._teardown_isolated_env()

    def test_33_creating_two_workspaces_produces_separate_sqlite_dbs(self):
        wa = self.client.post("/workspaces", json={"name": "Workspace A", "workspace_id": "ws_a"}).json()["workspace"]
        wb = self.client.post("/workspaces", json={"name": "Workspace B", "workspace_id": "ws_b"}).json()["workspace"]
        self.assertNotEqual(wa["database_path"], wb["database_path"])
        self.assertTrue(Path(wa["database_path"]).exists())
        self.assertTrue(Path(wb["database_path"]).exists())

    def test_34_uploading_to_workspace_a_not_visible_in_workspace_b(self):
        self.client.post("/workspaces", json={"name": "A", "workspace_id": "ws_a"})
        self.client.post("/workspaces", json={"name": "B", "workspace_id": "ws_b"})
        self.client.post(
            "/upload",
            data={"workspace_id": "ws_a"},
            files={"file": ("alpha.csv", b"id,secret\n1,A_ONLY\n", "text/csv")},
        )
        ds_a = self.client.get("/datasets", params={"workspace_id": "ws_a"}).json()
        ds_b = self.client.get("/datasets", params={"workspace_id": "ws_b"}).json()
        self.assertEqual(ds_a["count"], 1)
        self.assertEqual(ds_b["count"], 0)

    def test_35_querying_workspace_a_cannot_access_workspace_b_tables(self):
        self.client.post("/workspaces", json={"name": "A", "workspace_id": "ws_a"})
        self.client.post("/workspaces", json={"name": "B", "workspace_id": "ws_b"})
        self.client.post("/upload", data={"workspace_id": "ws_a"}, files={"file": ("a.csv", b"id,a_col\n1,x\n", "text/csv")})
        self.client.post("/upload", data={"workspace_id": "ws_b"}, files={"file": ("b.csv", b"id,b_col\n1,y\n", "text/csv")})

        # FakeLLM tries to query b_col inside ws_a; validation must block it.
        main.qwen_client = _DeterministicFakeLLM("SELECT id, b_col FROM dataset")
        resp = self.client.post("/query", json={"query": "Show b_col", "workspace_id": "ws_a"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertFalse(body["success"])
        self.assertEqual(body["error_category"], "sql_validation_failure")

    def test_36_explicit_cross_workspace_dataset_id_rejected(self):
        self.client.post("/workspaces", json={"name": "A", "workspace_id": "ws_a"})
        self.client.post("/workspaces", json={"name": "B", "workspace_id": "ws_b"})
        up = self.client.post("/upload", data={"workspace_id": "ws_a"}, files={"file": ("a.csv", b"id,val\n1,x\n", "text/csv")}).json()
        ds_a_id = up["dataset_id"]

        r_get = self.client.get(f"/datasets/{ds_a_id}", params={"workspace_id": "ws_b"})
        self.assertEqual(r_get.status_code, 403)
        r_query = self.client.post("/query", json={"query": "Show all", "workspace_id": "ws_b", "dataset_id": ds_a_id})
        self.assertEqual(r_query.status_code, 403)

    def test_37_schema_endpoint_scoped_to_selected_workspace(self):
        self.client.post("/workspaces", json={"name": "A", "workspace_id": "ws_a"})
        self.client.post("/workspaces", json={"name": "B", "workspace_id": "ws_b"})
        self.client.post("/upload", data={"workspace_id": "ws_a"}, files={"file": ("a.csv", b"id,col_a\n1,a\n", "text/csv")})
        self.client.post("/upload", data={"workspace_id": "ws_b"}, files={"file": ("b.csv", b"id,col_b\n1,b\n", "text/csv")})
        self.client.post("/workspaces/ws_b/select")
        schema_b = self.client.get("/schema").json()
        cols_b = [c["name"] for c in schema_b["schema"]["dataset"]["columns"]]
        self.assertEqual(cols_b, ["id", "col_b"])

    def test_38_nonexistent_workspace_rejected(self):
        r1 = self.client.get("/workspaces/does_not_exist")
        r2 = self.client.post("/workspaces/does_not_exist/select")
        r3 = self.client.post("/query", json={"query": "Show data", "workspace_id": "does_not_exist"})
        self.assertEqual(r1.status_code, 404)
        self.assertEqual(r2.status_code, 404)
        self.assertEqual(r3.status_code, 404)


class Phase2RestartRecoveryTests(unittest.TestCase, _IsolatedBackendMixin):
    def setUp(self):
        self._setup_isolated_env()

    def tearDown(self):
        self._teardown_isolated_env()

    def _simulate_backend_restart(self):
        main.active_workspace_id = DatasetRegistry.DEFAULT_WORKSPACE_ID
        main.current_database_path = None
        main.current_schema = None
        main.current_schema_profile = None
        main.pending_relationship_confirmations.clear()
        main.confirmed_relationships.clear()
        main.dataset_registry = DatasetRegistry()

    def test_39_restart_discovers_workspaces_and_datasets(self):
        self.client.post("/workspaces", json={"name": "Lab", "workspace_id": "ws_lab"})
        up = self.client.post("/upload", data={"workspace_id": "ws_lab"}, files={"file": ("lab.csv", b"id,val\n1,99\n", "text/csv")})
        self.assertEqual(up.status_code, 200)
        self._simulate_backend_restart()

        ws_list = [w["workspace_id"] for w in self.client.get("/workspaces").json()["workspaces"]]
        self.assertIn("ws_lab", ws_list)
        ds_list = self.client.get("/datasets", params={"workspace_id": "ws_lab"}).json()["datasets"]
        self.assertEqual(len(ds_list), 1)
        self.assertEqual(ds_list[0]["original_filename"], "lab.csv")

    def test_40_restart_recovers_schema_without_reupload(self):
        self.client.post("/upload", files={"file": ("students.csv", b"id,name,marks\n1,Ravi,85\n", "text/csv")})
        self._simulate_backend_restart()
        schema_resp = self.client.get("/schema")
        self.assertEqual(schema_resp.status_code, 200)
        self.assertEqual(schema_resp.json()["tables"], ["dataset"])

    def test_41_restart_executes_query_without_reupload(self):
        self.client.post("/upload", files={"file": ("students.csv", b"id,name,marks\n1,Ravi,85\n2,Priya,91\n", "text/csv")})
        self._simulate_backend_restart()
        main.qwen_client = _DeterministicFakeLLM("SELECT name, marks FROM dataset")
        q_resp = self.client.post("/query", json={"query": "Show student names and marks"})
        self.assertEqual(q_resp.status_code, 200)
        self.assertTrue(q_resp.json()["success"])
        self.assertEqual(q_resp.json()["result"]["row_count"], 2)

    def test_42_soft_deleted_dataset_stays_excluded_after_restart(self):
        up = self.client.post("/upload", files={"file": ("temp.csv", b"id,x\n1,10\n", "text/csv")}).json()
        self.client.delete(f"/datasets/{up['dataset_id']}")
        self._simulate_backend_restart()
        recovered = recover_workspace_state(main.dataset_registry, "default")
        self.assertEqual(recovered["active_tables"], [])
        self.assertEqual(self.client.get("/schema").status_code, 404)

    def test_43_missing_physical_table_or_db_detected_on_recovery(self):
        self.client.post("/workspaces", json={"name": "Broken", "workspace_id": "ws_broken"})
        up = self.client.post("/upload", data={"workspace_id": "ws_broken"}, files={"file": ("d.csv", b"id,x\n1,10\n", "text/csv")}).json()
        ws = main.dataset_registry.get_workspace("ws_broken")
        with closing(sqlite3.connect(ws["database_path"])) as conn:
            conn.execute(f'DROP TABLE "{up["table_name"]}"')
            conn.commit()
        self._simulate_backend_restart()
        recovered = recover_workspace_state(main.dataset_registry, "ws_broken")
        self.assertFalse(recovered["consistency_ok"])
        self.assertIn(up["table_name"], recovered["missing_tables"])

        # Missing DB file raises WorkspaceRecoveryError / HTTP 409.
        Path(ws["database_path"]).unlink()
        with self.assertRaises(WorkspaceRecoveryError):
            recover_workspace_state(main.dataset_registry, "ws_broken")
        r_schema = self.client.get("/schema", params={"workspace_id": "ws_broken"})
        self.assertEqual(r_schema.status_code, 409)

    def test_44_legacy_sqlite_bootstrap_preserves_existing_tables(self):
        legacy_db = self.db_dir / "nl_to_sql.db"
        with closing(sqlite3.connect(legacy_db)) as conn:
            conn.execute('CREATE TABLE "hospital" (id INTEGER, "NAME " TEXT)')
            conn.execute('INSERT INTO "hospital" VALUES (1, "Kiran")')
            conn.execute('CREATE TABLE "hospital_data_1" (id INTEGER, ward TEXT)')
            conn.execute('INSERT INTO "hospital_data_1" VALUES (1, "W1")')
            conn.commit()

        self._simulate_backend_restart()
        recovered = recover_workspace_state(main.dataset_registry, "default")
        self.assertEqual(sorted(recovered["active_tables"]), ["hospital", "hospital_data_1"])
        # Confirm row counts and data untouched.
        with closing(sqlite3.connect(legacy_db)) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM "hospital"').fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM "hospital_data_1"').fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
