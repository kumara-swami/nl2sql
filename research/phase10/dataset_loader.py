from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import random
from typing import Any


REQUIRED_FIELDS = (
    "id",
    "intent_id",
    "split",
    "category",
    "schema",
    "language",
    "question",
    "expected_sql",
    "validation_status",
)


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            stripped = raw.strip()
            if not stripped:
                continue
            obj = json.loads(stripped)
            obj.setdefault("_line_no", line_no)
            records.append(obj)
    return records


def verify_split_leakage(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify zero canonical intent overlap between dev and test splits."""
    intent_splits: dict[str, set[str]] = defaultdict(set)
    for rec in records:
        intent_splits[str(rec.get("intent_id", ""))].add(str(rec.get("split", "")))
    leaked = sorted(k for k, v in intent_splits.items() if len(v) > 1)
    by_split: dict[str, int] = defaultdict(int)
    intents_by_split: dict[str, set[str]] = defaultdict(set)
    for rec in records:
        sp = str(rec.get("split", ""))
        by_split[sp] += 1
        intents_by_split[sp].add(str(rec.get("intent_id", "")))
    return {
        "leakage_free": len(leaked) == 0,
        "leaked_intents": leaked,
        "record_counts": dict(sorted(by_split.items())),
        "intent_counts": {k: len(v) for k, v in sorted(intents_by_split.items())},
        "total_intents": len(intent_splits),
    }


def make_grouped_stratified_split(
    records: list[dict[str, Any]],
    *,
    dev_ratio: float = 0.70,
    seed: int = 42,
) -> dict[str, Any]:
    """
    Create a deterministic grouped, stratified split by canonical intent_id
    so all language variants of an intent stay together.
    """
    rng = random.Random(seed)
    intents_by_cat: dict[str, list[str]] = defaultdict(list)
    seen_intents: set[str] = set()
    for rec in records:
        iid = str(rec.get("intent_id", ""))
        if iid and iid not in seen_intents:
            seen_intents.add(iid)
            intents_by_cat[str(rec.get("category", "unknown"))].append(iid)

    assignment: dict[str, str] = {}
    for cat in sorted(intents_by_cat):
        group = sorted(intents_by_cat[cat])
        rng.shuffle(group)
        if len(group) == 1:
            assignment[group[0]] = "dev"
        else:
            n_dev = max(1, min(len(group) - 1, round(len(group) * dev_ratio)))
            for iid in group[:n_dev]:
                assignment[iid] = "dev"
            for iid in group[n_dev:]:
                assignment[iid] = "test"

    dev_ids = sorted(k for k, v in assignment.items() if v == "dev")
    test_ids = sorted(k for k, v in assignment.items() if v == "test")
    split_hash = sha256_text(json.dumps({"dev": dev_ids, "test": test_ids, "seed": seed}, sort_keys=True))
    return {
        "seed": seed,
        "dev_ratio_target": dev_ratio,
        "dev_intents": dev_ids,
        "test_intents": test_ids,
        "dev_intent_count": len(dev_ids),
        "test_intent_count": len(test_ids),
        "split_hash": split_hash,
        "assignment": assignment,
    }


def export_versioned_split(
    records: list[dict[str, Any]],
    output_dir: str | Path,
    *,
    dev_ratio: float = 0.70,
    seed: int = 42,
) -> dict[str, Any]:
    """Write derived grouped-stratified split JSONL files without modifying source."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    plan = make_grouped_stratified_split(records, dev_ratio=dev_ratio, seed=seed)
    assign = plan["assignment"]

    dev_path = out / "english_telugu_dev_70.jsonl"
    test_path = out / "english_telugu_test_30.jsonl"
    dev_count = 0
    test_count = 0
    with open(dev_path, "w", encoding="utf-8") as f_dev, open(test_path, "w", encoding="utf-8") as f_test:
        for rec in records:
            clean = {k: v for k, v in rec.items() if not k.startswith("_")}
            clean["derived_split"] = assign[str(clean["intent_id"])]
            line = json.dumps(clean, ensure_ascii=False) + "\n"
            if clean["derived_split"] == "dev":
                f_dev.write(line)
                dev_count += 1
            else:
                f_test.write(line)
                test_count += 1

    manifest = {
        "seed": seed,
        "dev_ratio_target": dev_ratio,
        "split_hash": plan["split_hash"],
        "dev_intent_count": plan["dev_intent_count"],
        "test_intent_count": plan["test_intent_count"],
        "dev_record_count": dev_count,
        "test_record_count": test_count,
        "dev_sha256": sha256_file(dev_path),
        "test_sha256": sha256_file(test_path),
    }
    (out / "split_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
