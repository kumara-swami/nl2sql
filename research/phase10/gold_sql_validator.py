from __future__ import annotations

from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from typing import Any

import sqlglot
from sqlglot import exp

from .dataset_loader import load_jsonl, sha256_file


# Strictly synthetic validation fixtures (NOT production data, NOT human-verified gold results!).
# Used ONLY to check SQL parsing, table/column existence, and read-only SQLite execution.
SYNTHETIC_FIXTURE_DDL: dict[str, list[str]] = {
    "students": [
        "CREATE TABLE students (student_id INTEGER PRIMARY KEY, name TEXT, department TEXT, age INTEGER, marks REAL)",
        "INSERT INTO students VALUES (1,'Aarav','CSE',20,88.0),(2,'Ananya','CSE',21,92.5),(3,'Rohan','ECE',20,76.0),(4,'Meera','ECE',22,84.0),(5,'Vikram','MECH',21,58.0)",
    ],
    "customers": [
        "CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name TEXT, city TEXT, email TEXT, phone TEXT)",
        "INSERT INTO customers VALUES (1,'Ravi','Visakhapatnam','ravi@example.com','9000000001'),(2,'Priya','Hyderabad',NULL,'9000000002'),(3,'Kiran','Visakhapatnam','kiran@example.com',NULL)",
    ],
    "employees": [
        "CREATE TABLE employees (employee_id INTEGER PRIMARY KEY, name TEXT, department TEXT, salary REAL)",
        "INSERT INTO employees VALUES (1,'Sita','Engineering',95000.0),(2,'Arjun','Engineering',82000.0),(3,'Divya','Sales',61000.0),(4,'Kiran','HR',54000.0)",
    ],
    "products": [
        "CREATE TABLE products (product_id INTEGER PRIMARY KEY, product_name TEXT, category TEXT, price REAL)",
        "INSERT INTO products VALUES (1,'Laptop','Electronics',75000.0),(2,'Mouse','Electronics',1200.0),(3,'Desk','Furniture',18000.0),(4,'Chair','Furniture',8500.0)",
    ],
    "regional_sales": [
        "CREATE TABLE regional_sales (sale_id INTEGER PRIMARY KEY, region TEXT, sales REAL)",
        "INSERT INTO regional_sales VALUES (1,'Coastal',14500.0),(2,'North',12000.0),(3,'Deccan',5500.0),(4,'Coastal',4000.0)",
    ],
    "patients": [
        "CREATE TABLE patients (patient_id INTEGER PRIMARY KEY, name TEXT, age INTEGER, city TEXT)",
        "INSERT INTO patients VALUES (1,'Lakshmi',45,'Guntur'),(2,'Ramesh',62,'Vijayawada'),(3,'Suresh',34,'Guntur')",
    ],
    "ecommerce": [
        "CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name TEXT, city TEXT, email TEXT, phone TEXT)",
        "CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER, total_amount REAL, FOREIGN KEY(customer_id) REFERENCES customers(customer_id))",
        "INSERT INTO customers VALUES (1,'Ravi','Visakhapatnam','ravi@example.com','9000000001'),(2,'Priya','Hyderabad',NULL,'9000000002'),(3,'Kiran','Guntur','kiran@example.com',NULL)",
        "INSERT INTO orders VALUES (10,1,4500.0),(11,1,2100.0),(12,2,8900.0),(13,3,1500.0)",
    ],
}


def _create_fixture_db(schema_name: str, db_path: Path) -> dict[str, Any]:
    stmts = SYNTHETIC_FIXTURE_DDL[schema_name]
    with closing(sqlite3.connect(str(db_path))) as conn:
        for stmt in stmts:
            conn.execute(stmt)
        conn.commit()
    schema_fp = hashlib.sha256("\n".join(stmts).encode("utf-8")).hexdigest()
    return {
        "schema_name": schema_name,
        "db_sha256": sha256_file(db_path),
        "schema_fingerprint": schema_fp,
        "fixture_kind": "synthetic_validation_fixture",
    }


def _get_db_tables_and_columns(db_path: Path) -> dict[str, set[str]]:
    info: dict[str, set[str]] = {}
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
        tbls = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for t in tbls:
            cols = {r[1].casefold() for r in conn.execute(f'PRAGMA table_info("{t}")').fetchall()}
            info[t.casefold()] = cols
    return info


def execute_read_only(db_path: Path, sql: str) -> dict[str, Any]:
    """Execute a single SELECT strictly read-only (`mode=ro` + `PRAGMA query_only=ON`)."""
    parsed = sqlglot.parse(sql.strip().rstrip(";"), read="sqlite")
    if len(parsed) != 1 or not isinstance(parsed[0], (exp.Select, exp.Union)):
        return {"ok": False, "error": "Non-SELECT or multi-statement SQL refused by validator.", "rows": None, "columns": None}

    has_order_by = parsed[0].find(exp.Order) is not None
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only = ON")
        conn.row_factory = sqlite3.Row
        cur = conn.execute(sql.strip().rstrip(";"))
        cols = [d[0] for d in (cur.description or [])]
        raw_rows = cur.fetchall()
    rows = [dict(r) for r in raw_rows]
    return {
        "ok": True,
        "error": None,
        "columns": cols,
        "rows": rows,
        "row_count": len(rows),
        "order_sensitive": has_order_by,
    }


def validate_all_gold_sql(dataset_path: str | Path, output_path: str | Path | None = None) -> dict[str, Any]:
    records = load_jsonl(dataset_path)
    results = []
    status_counts: Counter[str] = Counter()
    db_fingerprints: dict[str, dict[str, Any]] = {}

    with tempfile.TemporaryDirectory(prefix="phase10_1_gold_") as tmp:
        tmp_path = Path(tmp)
        schema_dbs: dict[str, Path] = {}
        schema_meta: dict[str, dict[str, set[str]]] = {}
        for s_name in sorted(SYNTHETIC_FIXTURE_DDL):
            p = tmp_path / f"{s_name}.db"
            db_fingerprints[s_name] = _create_fixture_db(s_name, p)
            schema_dbs[s_name] = p
            schema_meta[s_name] = _get_db_tables_and_columns(p)

        for rec in records:
            rid = rec["id"]
            schema_name = str(rec.get("schema", ""))
            sql = str(rec.get("expected_sql", "")).strip()
            cat = str(rec.get("category", ""))

            if cat == "conversational_followup":
                entry = {
                    "id": rid,
                    "schema": schema_name,
                    "status": "skipped_requires_prior_context",
                    "sql_exists": bool(sql),
                    "parse_ok": None,
                    "tables_exist": None,
                    "columns_exist": None,
                    "exec_ok": None,
                    "human_verified": False,
                }
                status_counts[entry["status"]] += 1
                results.append(entry)
                continue

            if not sql:
                entry = {"id": rid, "schema": schema_name, "status": "missing_sql", "sql_exists": False, "human_verified": False}
                status_counts[entry["status"]] += 1
                results.append(entry)
                continue

            if schema_name not in schema_dbs:
                entry = {"id": rid, "schema": schema_name, "status": "missing_fixture_schema", "sql_exists": True, "human_verified": False}
                status_counts[entry["status"]] += 1
                results.append(entry)
                continue

            try:
                parsed = sqlglot.parse_one(sql.rstrip(";"), read="sqlite")
            except Exception as exc:
                entry = {"id": rid, "schema": schema_name, "status": "parse_error", "error": str(exc), "sql_exists": True, "parse_ok": False, "human_verified": False}
                status_counts[entry["status"]] += 1
                results.append(entry)
                continue

            avail = schema_meta[schema_name]
            ref_tables = {t.name.casefold() for t in parsed.find_all(exp.Table) if t.name}
            missing_tables = sorted(ref_tables - set(avail.keys()))
            all_cols = set().union(*(avail[t] for t in ref_tables if t in avail)) if ref_tables else set()
            ref_cols = {c.name.casefold() for c in parsed.find_all(exp.Column) if c.name and c.name != "*"}
            aliases = {a.alias.casefold() for a in parsed.find_all(exp.Alias) if a.alias}
            missing_cols = sorted(ref_cols - all_cols - aliases)

            exec_res = execute_read_only(schema_dbs[schema_name], sql) if (not missing_tables and not missing_cols) else {"ok": False, "error": f"missing_tables={missing_tables}, missing_cols={missing_cols}"}
            status = "executed_synthetic_ok_pending_human_review" if exec_res["ok"] else "execution_or_schema_error"
            status_counts[status] += 1
            results.append({
                "id": rid,
                "schema": schema_name,
                "status": status,
                "sql_exists": True,
                "parse_ok": True,
                "tables_exist": len(missing_tables) == 0,
                "columns_exist": len(missing_cols) == 0,
                "missing_tables": missing_tables,
                "missing_cols": missing_cols,
                "exec_ok": exec_res["ok"],
                "exec_error": exec_res.get("error"),
                "order_sensitive": exec_res.get("order_sensitive"),
                "synthetic_row_count": exec_res.get("row_count"),
                "human_verified": False,  # ALWAYS False until human review!
            })

    summary = {
        "source_dataset_sha256": sha256_file(dataset_path),
        "total_records": len(records),
        "status_counts": dict(sorted(status_counts.items())),
        "fixture_databases": db_fingerprints,
        "notice": "Synthetic validation fixtures only — NOT production data and NOT human-verified expected results. Original dataset unmodified.",
        "records": results,
    }
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[2]
    res = validate_all_gold_sql(
        repo / "backend" / "evaluation" / "datasets" / "english_telugu_nl2sql.jsonl",
        repo / "research" / "phase10" / "artifacts" / "gold_sql_validation_report.json",
    )
    print(json.dumps({k: v for k, v in res.items() if k != "records"}, indent=2))
