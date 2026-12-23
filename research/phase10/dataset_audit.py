from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path
import re
from typing import Any

import sqlglot
from sqlglot import exp

from .dataset_loader import REQUIRED_FIELDS, load_jsonl, sha256_file, verify_split_leakage


_TELUGU_RE = re.compile(r"[\u0C00-\u0C7F]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_TOKEN_RE = re.compile(r"[\w\u0C00-\u0C7F]+")

# Canonical schemas inferred from dataset & Phase 7 tests for structural checks
KNOWN_SCHEMA_TABLES: dict[str, set[str]] = {
    "students": {"students"},
    "customers": {"customers"},
    "employees": {"employees"},
    "products": {"products"},
    "regional_sales": {"regional_sales"},
    "patients": {"patients"},
    "ecommerce": {"customers", "orders"},
    "conversational": {"students", "customers"},
}


def _has_telugu(text: str) -> bool:
    return bool(_TELUGU_RE.search(text or ""))


def _has_latin(text: str) -> bool:
    return bool(_LATIN_RE.search(text or ""))


def _sql_features(sql: str | None) -> dict[str, Any]:
    if not sql or not str(sql).strip():
        return {"parse_ok": False, "error": "empty_sql", "tables": [], "columns": [], "has_join": False, "has_agg": False, "has_group_by": False, "has_having": False, "has_order_by": False, "has_limit": False}
    try:
        parsed = sqlglot.parse_one(str(sql), read="sqlite")
        tables = sorted({t.name.casefold() for t in parsed.find_all(exp.Table) if t.name})
        columns = sorted({c.name.casefold() for c in parsed.find_all(exp.Column) if c.name})
        return {
            "parse_ok": True,
            "error": None,
            "tables": tables,
            "columns": columns,
            "has_join": any(parsed.find_all(exp.Join)),
            "has_agg": any(parsed.find_all(exp.AggFunc)),
            "has_group_by": parsed.find(exp.Group) is not None,
            "has_having": parsed.find(exp.Having) is not None,
            "has_order_by": parsed.find(exp.Order) is not None,
            "has_limit": parsed.find(exp.Limit) is not None,
        }
    except Exception as exc:
        return {"parse_ok": False, "error": str(exc), "tables": [], "columns": [], "has_join": False, "has_agg": False, "has_group_by": False, "has_having": False, "has_order_by": False, "has_limit": False}


def _normalize_question(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().casefold())


def _token_set(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(_normalize_question(text)))


def audit_dataset(dataset_path: str | Path) -> dict[str, Any]:
    path = Path(dataset_path)
    records = load_jsonl(path)
    issues: list[dict[str, Any]] = []

    seen_ids: Counter[str] = Counter()
    seen_questions: dict[str, list[str]] = defaultdict(list)
    intents: dict[str, list[dict[str, Any]]] = defaultdict(list)
    lang_counts: Counter[str] = Counter()
    cat_counts: Counter[str] = Counter()
    schema_counts: Counter[str] = Counter()
    val_status_counts: Counter[str] = Counter()
    feature_counts: Counter[str] = Counter()

    for rec in records:
        rid = str(rec.get("id", "<missing>"))
        seen_ids[rid] += 1
        lang = str(rec.get("language", ""))
        cat = str(rec.get("category", ""))
        schema = str(rec.get("schema", ""))
        q = str(rec.get("question", ""))
        sql = rec.get("expected_sql")
        val_status = str(rec.get("validation_status", "<missing>"))

        lang_counts[lang] += 1
        cat_counts[cat] += 1
        schema_counts[schema] += 1
        val_status_counts[val_status] += 1
        intents[str(rec.get("intent_id", ""))].append(rec)

        # Missing required fields
        missing = [f for f in REQUIRED_FIELDS if f not in rec or rec.get(f) is None or str(rec.get(f)).strip() == ""]
        if missing:
            issues.append({"id": rid, "type": "missing_fields", "severity": "high", "detail": f"Missing: {missing}"})

        # Missing expected execution result / ambiguity metadata
        if "expected_rows" not in rec and "expected_result" not in rec:
            # Noted globally below to avoid 400 noisy rows
            pass

        # Duplicate question check
        nq = _normalize_question(q)
        seen_questions[nq].append(rid)

        # Language-script consistency
        has_te = _has_telugu(q)
        has_lat = _has_latin(q)
        if lang == "te" and not has_te:
            issues.append({"id": rid, "type": "language_tag_mismatch", "severity": "high", "detail": "Tagged 'te' but contains zero Telugu Unicode characters."})
        elif lang == "mixed" and not (has_te and has_lat):
            issues.append({"id": rid, "type": "language_tag_mismatch", "severity": "medium", "detail": f"Tagged 'mixed' but has_telugu={has_te}, has_latin={has_lat}."})
        elif lang == "transliterated_te" and has_te:
            issues.append({"id": rid, "type": "language_tag_mismatch", "severity": "high", "detail": "Tagged 'transliterated_te' (Romanized) but contains Telugu Unicode."})
        elif lang == "en" and has_te:
            issues.append({"id": rid, "type": "language_tag_mismatch", "severity": "high", "detail": "Tagged 'en' but contains Telugu Unicode."})

        # SQL parse & feature checks
        feats = _sql_features(sql)
        if not feats["parse_ok"]:
            issues.append({"id": rid, "type": "invalid_sql", "severity": "critical", "detail": f"SQL parse failed: {feats['error']}"})
        else:
            if feats["has_join"]:
                feature_counts["has_join"] += 1
            if feats["has_agg"]:
                feature_counts["has_agg"] += 1
            if feats["has_group_by"]:
                feature_counts["has_group_by"] += 1
            if feats["has_having"]:
                feature_counts["has_having"] += 1
            if feats["has_order_by"]:
                feature_counts["has_order_by"] += 1
            if feats["has_limit"]:
                feature_counts["has_limit"] += 1

            expected_tbls = KNOWN_SCHEMA_TABLES.get(schema)
            if expected_tbls:
                unexpected = sorted(set(feats["tables"]) - expected_tbls)
                if unexpected:
                    issues.append({"id": rid, "type": "schema_table_mismatch", "severity": "high", "detail": f"SQL references {unexpected} not in schema '{schema}' ({sorted(expected_tbls)})."})

    # Duplicate IDs
    dup_ids = sorted(k for k, v in seen_ids.items() if v > 1)
    for d in dup_ids:
        issues.append({"id": d, "type": "duplicate_id", "severity": "critical", "detail": f"Appears {seen_ids[d]} times."})

    # Exact duplicate questions
    exact_dup_questions = []
    for nq, rids in seen_questions.items():
        if len(rids) > 1:
            exact_dup_questions.append({"count": len(rids), "ids": rids, "sample": nq[:100]})
            issues.append({"id": ",".join(rids), "type": "duplicate_question", "severity": "medium", "detail": f"Identical question shared by {len(rids)} records."})

    # Near-duplicate English questions across DIFFERENT intents (Jaccard >= 0.90)
    en_records = [r for r in records if r.get("language") == "en"]
    near_dups = []
    for i in range(len(en_records)):
        t1 = _token_set(en_records[i]["question"])
        if not t1:
            continue
        for j in range(i + 1, len(en_records)):
            if en_records[i]["intent_id"] == en_records[j]["intent_id"]:
                continue
            t2 = _token_set(en_records[j]["question"])
            if not t2:
                continue
            jacc = len(t1 & t2) / len(t1 | t2)
            if jacc >= 0.90 and _normalize_question(en_records[i]["question"]) != _normalize_question(en_records[j]["question"]):
                near_dups.append({
                    "id_a": en_records[i]["id"],
                    "id_b": en_records[j]["id"],
                    "jaccard": round(jacc, 3),
                })

    # Intent-group consistency checks (expect 4 distinct languages & identical expected_sql)
    incomplete_intents = []
    sql_divergent_intents = []
    split_divergent_intents = []
    for iid, grp in sorted(intents.items()):
        langs = {r.get("language") for r in grp}
        sqls = {re.sub(r"\s+", " ", str(r.get("expected_sql", "")).strip().rstrip(";")).casefold() for r in grp}
        splits = {r.get("split") for r in grp}
        if langs != {"en", "te", "mixed", "transliterated_te"} or len(grp) != 4:
            incomplete_intents.append({"intent_id": iid, "count": len(grp), "langs": sorted(str(x) for x in langs)})
            issues.append({"id": iid, "type": "incomplete_intent_group", "severity": "high", "detail": f"Expected 4 language variants, got {len(grp)} ({sorted(langs)})."})
        if len(sqls) > 1:
            sql_divergent_intents.append({"intent_id": iid, "sql_variants": len(sqls)})
            issues.append({"id": iid, "type": "intent_sql_mismatch", "severity": "high", "detail": f"Language variants share intent_id but have {len(sqls)} different expected_sql strings."})
        if len(splits) > 1:
            split_divergent_intents.append({"intent_id": iid, "splits": sorted(str(x) for x in splits)})
            issues.append({"id": iid, "type": "cross_split_leakage", "severity": "critical", "detail": f"Intent appears in multiple splits: {sorted(splits)}."})

    # Metadata gaps (dataset-wide)
    missing_expected_rows = sum(1 for r in records if "expected_rows" not in r and "expected_result" not in r)
    missing_ambiguity = sum(1 for r in records if "ambiguity" not in r and "requires_clarification" not in r)
    missing_conv_ref = sum(1 for r in records if r.get("category") == "conversational_followup" and "conversation_id" not in r)
    if missing_expected_rows:
        issues.append({"id": "DATASET_WIDE", "type": "missing_expected_results", "severity": "medium", "detail": f"{missing_expected_rows}/{len(records)} records lack pre-computed expected_rows/expected_result."})
    if missing_ambiguity:
        issues.append({"id": "DATASET_WIDE", "type": "missing_ambiguity_metadata", "severity": "low", "detail": f"{missing_ambiguity}/{len(records)} records lack ambiguity/clarification annotation."})
    if missing_conv_ref:
        issues.append({"id": "DATASET_WIDE", "type": "missing_conversation_ref", "severity": "medium", "detail": f"{missing_conv_ref} conversational_followup records lack explicit conversation_id / prior turn reference."})

    split_report = verify_split_leakage(records)
    return {
        "dataset_path": str(path),
        "dataset_sha256": sha256_file(path),
        "total_records": len(records),
        "unique_ids": len(seen_ids),
        "duplicate_ids": dup_ids,
        "language_counts": dict(sorted(lang_counts.items())),
        "category_counts": dict(sorted(cat_counts.items())),
        "schema_counts": dict(sorted(schema_counts.items())),
        "validation_status_counts": dict(sorted(val_status_counts.items())),
        "sql_feature_counts": dict(sorted(feature_counts.items())),
        "split_integrity": split_report,
        "exact_duplicate_questions": exact_dup_questions,
        "near_duplicate_en_pairs_count": len(near_dups),
        "near_duplicate_en_pairs_sample": near_dups[:15],
        "incomplete_intents": incomplete_intents,
        "sql_divergent_intents": sql_divergent_intents,
        "split_divergent_intents": split_divergent_intents,
        "issue_count": len(issues),
        "issues_by_type": dict(Counter(i["type"] for i in issues)),
        "issues_by_severity": dict(Counter(i["severity"] for i in issues)),
        "issues": issues,
    }


def main() -> int:
    repo = Path(__file__).resolve().parents[2]
    ds_path = repo / "backend" / "evaluation" / "datasets" / "english_telugu_nl2sql.jsonl"
    out_dir = repo / "research" / "phase10" / "artifacts"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = audit_dataset(ds_path)
    out_file = out_dir / "dataset_quality_audit.json"
    out_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in {"issues", "exact_duplicate_questions", "near_duplicate_en_pairs_sample"}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
