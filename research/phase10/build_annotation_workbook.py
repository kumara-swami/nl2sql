from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from .dataset_audit import _sql_features
from .dataset_loader import load_jsonl


COLUMNS = [
    "Record ID",
    "Canonical Intent ID",
    "Original Split",
    "Category",
    "Schema",
    "Original Question",
    "Language",
    "Expected SQL",
    "Translation Validity",
    "Intent Correctness",
    "SQL Correctness",
    "Schema Correctness",
    "Expected Execution Correctness",
    "Expected Result Correctness",
    "Ambiguity",
    "Query Complexity",
    "Annotator Decision",
    "Reviewer Notes",
    "Adjudication Status",
    "Validation Timestamp",
]


def _estimate_complexity(sql: str | None) -> str:
    f = _sql_features(sql)
    if not f["parse_ok"]:
        return "unknown"
    score = (
        (2 if f["has_join"] else 0)
        + (2 if f["has_having"] else 0)
        + (1 if f["has_group_by"] else 0)
        + (1 if f["has_agg"] else 0)
        + (1 if f["has_order_by"] else 0)
        + (1 if f["has_limit"] else 0)
    )
    if score == 0:
        return "simple"
    if score <= 2:
        return "medium"
    return "complex"


def build_annotation_files(
    dataset_path: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    records = load_jsonl(dataset_path)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    xlsx_path = out / "english_telugu_annotation_workbook.xlsx"
    csv_path = out / "english_telugu_annotation_sheet.csv"

    wb = Workbook()
    ws = wb.active
    ws.title = "Annotations"
    ws.append(COLUMNS)

    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx in range(1, len(COLUMNS) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    csv_rows = []
    for rec in records:
        row = [
            rec.get("id", ""),
            rec.get("intent_id", ""),
            rec.get("split", ""),
            rec.get("category", ""),
            rec.get("schema", ""),
            rec.get("question", ""),
            rec.get("language", ""),
            rec.get("expected_sql", ""),
            "",  # Translation Validity (human-filled)
            "",  # Intent Correctness
            "",  # SQL Correctness
            "",  # Schema Correctness
            "",  # Expected Execution Correctness
            "",  # Expected Result Correctness
            "",  # Ambiguity
            _estimate_complexity(rec.get("expected_sql")),
            "unreviewed",  # Strictly unreviewed until actual human review!
            "",  # Reviewer Notes
            "pending",  # Adjudication Status
            "",  # Validation Timestamp
        ]
        ws.append(row)
        csv_rows.append(row)

    last_row = len(records) + 1
    # Data validation dropdowns
    dv_yn = DataValidation(type="list", formula1='"valid,invalid,needs_edit,n_a"', allow_blank=True)
    dv_amb = DataValidation(type="list", formula1='"unambiguous,ambiguous_clarify,underspecified"', allow_blank=True)
    dv_cplx = DataValidation(type="list", formula1='"simple,medium,complex,unknown"', allow_blank=True)
    dv_dec = DataValidation(
        type="list",
        formula1='"unreviewed,human_validated,disputed,corrected_pending_review,rejected"',
        allow_blank=False,
    )
    dv_adj = DataValidation(type="list", formula1='"pending,agreed,adjudicated,single_reviewer"', allow_blank=True)

    for dv, col_letter in (
        (dv_yn, "I"),
        (dv_yn, "J"),
        (dv_yn, "K"),
        (dv_yn, "L"),
        (dv_yn, "M"),
        (dv_yn, "N"),
        (dv_amb, "O"),
        (dv_cplx, "P"),
        (dv_dec, "Q"),
        (dv_adj, "S"),
    ):
        ws.add_data_validation(dv)
        dv.add(f"{col_letter}2:{col_letter}{last_row}")

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:T{last_row}"
    widths = {
        "A": 24, "B": 16, "C": 12, "D": 22, "E": 15,
        "F": 48, "G": 16, "H": 48, "I": 16, "J": 16,
        "K": 16, "L": 16, "M": 18, "N": 18, "O": 18,
        "P": 14, "Q": 24, "R": 32, "S": 18, "T": 20,
    }
    for col, w in widths.items():
        ws.column_dimensions[col].width = w

    # Instructions sheet
    ws_info = wb.create_sheet("Instructions")
    instructions = [
        ("NL2SQL Phase 10 Human Annotation Workbook", ""),
        ("Source Dataset", "backend/evaluation/datasets/english_telugu_nl2sql.jsonl (400 records, 100 intents x 4 languages)"),
        ("IMPORTANT", "All 400 rows start as 'unreviewed'. Never bulk-mark 'human_validated' without genuine human review."),
        ("Allowed Annotator Decisions", "unreviewed | human_validated | disputed | corrected_pending_review | rejected"),
        ("Held-out Test Split Policy", "Keep all 4 language variants of the same Canonical Intent ID in the same split; use 2 independent reviewers where feasible."),
        ("Guidelines Document", "docs/phase-reports/PHASE_10_ANNOTATION_GUIDELINES.md"),
    ]
    for r in instructions:
        ws_info.append(list(r))
    ws_info.column_dimensions["A"].width = 32
    ws_info.column_dimensions["B"].width = 88

    wb.save(xlsx_path)

    with open(csv_path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(COLUMNS)
        writer.writerows(csv_rows)

    return {
        "record_count": len(records),
        "all_unreviewed": True,
        "xlsx_path": str(xlsx_path),
        "csv_path": str(csv_path),
    }


def main() -> int:
    import json
    repo = Path(__file__).resolve().parents[2]
    ds_path = repo / "backend" / "evaluation" / "datasets" / "english_telugu_nl2sql.jsonl"
    out_dir = repo / "research" / "phase10" / "annotations"
    print(json.dumps(build_annotation_files(ds_path, out_dir), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
