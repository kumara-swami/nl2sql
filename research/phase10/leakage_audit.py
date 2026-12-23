from __future__ import annotations

from collections import defaultdict
from difflib import SequenceMatcher
import json
from pathlib import Path
import random
import re
from typing import Any

from .dataset_loader import load_jsonl, sha256_file, sha256_text


_TOKEN_RE = re.compile(r"[\w\u0C00-\u0C7F]+")
SIMILARITY_JACCARD_THRESHOLD = 0.80
SIMILARITY_SEQ_THRESHOLD = 0.85


def _norm_q(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().casefold())


def _norm_sql(sql: str | None) -> str:
    return re.sub(r"\s+", " ", str(sql or "").strip().rstrip(";").casefold())


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(_norm_q(text)))


class _UnionFind:
    def __init__(self, items: list[str]) -> None:
        self.parent = {x: x for x in items}

    def find(self, x: str) -> str:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def find_exact_duplicate_groups(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_q: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_q[_norm_q(rec.get("question", ""))].append(rec)

    groups = []
    for nq, items in sorted(by_q.items()):
        if len(items) < 2:
            continue
        intents = sorted({str(r["intent_id"]) for r in items})
        sqls = sorted({_norm_sql(r.get("expected_sql")) for r in items})
        schemas = sorted({str(r["schema"]) for r in items})
        langs = sorted({str(r["language"]) for r in items})
        is_true_dup = len(sqls) == 1 and len(schemas) == 1 and len(langs) == 1
        groups.append({
            "normalized_question": nq,
            "language": langs[0] if len(langs) == 1 else langs,
            "record_ids": sorted(str(r["id"]) for r in items),
            "intent_ids": intents,
            "schemas": schemas,
            "expected_sql_variants": sqls,
            "classification": "true_duplicate" if is_true_dup else "different_context_or_sql",
            "count": len(items),
        })
    return groups


def find_near_duplicate_pairs(
    records: list[dict[str, Any]],
    *,
    jaccard_threshold: float = SIMILARITY_JACCARD_THRESHOLD,
    seq_threshold: float = SIMILARITY_SEQ_THRESHOLD,
) -> list[dict[str, Any]]:
    """Detect near-duplicate English questions across distinct canonical intents."""
    en_items = [r for r in records if r.get("language") == "en"]
    pairs = []
    for i in range(len(en_items)):
        a = en_items[i]
        qa = _norm_q(a["question"])
        ta = _tokens(qa)
        for j in range(i + 1, len(en_items)):
            b = en_items[j]
            if a["intent_id"] == b["intent_id"]:
                continue
            qb = _norm_q(b["question"])
            if qa == qb:
                continue
            tb = _tokens(qb)
            jacc = len(ta & tb) / len(ta | tb) if (ta | tb) else 0.0
            seq = SequenceMatcher(None, qa, qb).ratio()
            if jacc >= jaccard_threshold or seq >= seq_threshold:
                pairs.append({
                    "id_a": a["id"],
                    "id_b": b["id"],
                    "intent_a": a["intent_id"],
                    "intent_b": b["intent_id"],
                    "schema_a": a["schema"],
                    "schema_b": b["schema"],
                    "jaccard": round(jacc, 4),
                    "sequence_ratio": round(seq, 4),
                    "question_a": a["question"],
                    "question_b": b["question"],
                })
    pairs.sort(key=lambda p: (-max(p["jaccard"], p["sequence_ratio"]), p["id_a"], p["id_b"]))
    return pairs


def build_connected_intent_groups(
    records: list[dict[str, Any]],
    exact_groups: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """
    Build connected groups from:
      1. Canonical intent_id (all 4 languages)
      2. Confirmed exact duplicate question groups
      3. Conversational followup records (kept in one partition together)
    """
    all_intents = sorted({str(r["intent_id"]) for r in records})
    uf = _UnionFind(all_intents)

    for grp in exact_groups:
        if grp["classification"] == "true_duplicate":
            ids = grp["intent_ids"]
            for other in ids[1:]:
                uf.union(ids[0], other)

    conv_intents = sorted({str(r["intent_id"]) for r in records if r.get("category") == "conversational_followup"})
    for other in conv_intents[1:]:
        uf.union(conv_intents[0], other)

    clusters: dict[str, list[str]] = defaultdict(list)
    for iid in all_intents:
        clusters[uf.find(iid)].append(iid)
    return {k: sorted(v) for k, v in sorted(clusters.items())}


def check_split_leakage(
    dev_records: list[dict[str, Any]],
    test_records: list[dict[str, Any]],
) -> dict[str, Any]:
    dev_intents = {str(r["intent_id"]) for r in dev_records}
    test_intents = {str(r["intent_id"]) for r in test_records}
    intent_overlap = sorted(dev_intents & test_intents)

    dev_qs = {_norm_q(r["question"]) for r in dev_records}
    test_qs = {_norm_q(r["question"]) for r in test_records}
    exact_q_overlap = sorted(dev_qs & test_qs)

    dev_conv = {str(r["intent_id"]) for r in dev_records if r.get("category") == "conversational_followup"}
    test_conv = {str(r["intent_id"]) for r in test_records if r.get("category") == "conversational_followup"}
    conv_split = bool(dev_conv and test_conv)

    return {
        "leakage_free": (len(intent_overlap) == 0 and len(exact_q_overlap) == 0 and not conv_split),
        "intent_overlap": intent_overlap,
        "exact_question_overlap_count": len(exact_q_overlap),
        "exact_question_overlap": exact_q_overlap,
        "conversational_split_across_partitions": conv_split,
        "dev_intent_count": len(dev_intents),
        "test_intent_count": len(test_intents),
        "dev_record_count": len(dev_records),
        "test_record_count": len(test_records),
    }


def export_corrected_split_v2(
    records: list[dict[str, Any]],
    connected_groups: dict[str, list[str]],
    output_dir: str | Path,
    *,
    dev_ratio: float = 0.70,
    seed: int = 42,
) -> dict[str, Any]:
    """Export leakage-free grouped stratified split v2 keeping duplicate & conv clusters intact."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    # Determine dominant category per connected group for stratification
    cat_by_intent = {str(r["intent_id"]): str(r["category"]) for r in records}
    groups_by_cat: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    for root, members in sorted(connected_groups.items()):
        groups_by_cat[cat_by_intent[members[0]]].append((root, members))

    rng = random.Random(seed)
    intent_to_split: dict[str, str] = {}
    for cat in sorted(groups_by_cat):
        bucket = list(groups_by_cat[cat])
        rng.shuffle(bucket)
        total_intents = sum(len(m) for _, m in bucket)
        target_dev = max(1, round(total_intents * dev_ratio))
        if len(bucket) == 1:
            # Keep single-cluster categories (like conversational_followup) together in test
            # so multi-turn follow-ups remain testable in held-out evaluation!
            split_choice = "test" if cat == "conversational_followup" else "dev"
            for iid in bucket[0][1]:
                intent_to_split[iid] = split_choice
            continue
        cur_dev = 0
        for idx, (_, members) in enumerate(bucket):
            remaining = len(bucket) - idx
            if cur_dev < target_dev and (remaining > 1 or cur_dev == 0):
                for iid in members:
                    intent_to_split[iid] = "dev"
                cur_dev += len(members)
            else:
                for iid in members:
                    intent_to_split[iid] = "test"

    dev_records = []
    test_records = []
    for rec in records:
        clean = {k: v for k, v in rec.items() if not k.startswith("_")}
        sp = intent_to_split[str(clean["intent_id"])]
        clean["derived_split_v2"] = sp
        if sp == "dev":
            dev_records.append(clean)
        else:
            test_records.append(clean)

    dev_path = out / "english_telugu_dev_v2.jsonl"
    test_path = out / "english_telugu_test_v2.jsonl"
    with open(dev_path, "w", encoding="utf-8") as fd:
        for r in dev_records:
            fd.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(test_path, "w", encoding="utf-8") as ft:
        for r in test_records:
            ft.write(json.dumps(r, ensure_ascii=False) + "\n")

    check = check_split_leakage(dev_records, test_records)
    dev_ids = sorted({str(r["intent_id"]) for r in dev_records})
    test_ids = sorted({str(r["intent_id"]) for r in test_records})
    manifest = {
        "version": "v2_connected_groups",
        "seed": seed,
        "dev_ratio_target": dev_ratio,
        "split_hash": sha256_text(json.dumps({"dev": dev_ids, "test": test_ids, "seed": seed}, sort_keys=True)),
        "connected_group_count": len(connected_groups),
        "dev_sha256": sha256_file(dev_path),
        "test_sha256": sha256_file(test_path),
        "leakage_check": check,
    }
    (out / "split_manifest_v2.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def run_audit() -> dict[str, Any]:
    repo = Path(__file__).resolve().parents[2]
    ds_path = repo / "backend" / "evaluation" / "datasets" / "english_telugu_nl2sql.jsonl"
    records = load_jsonl(ds_path)

    exact_groups = find_exact_duplicate_groups(records)
    near_pairs = find_near_duplicate_pairs(records)
    connected = build_connected_intent_groups(records, exact_groups)

    v1_dev = load_jsonl(repo / "research" / "phase10" / "derived_splits" / "english_telugu_dev_70.jsonl")
    v1_test = load_jsonl(repo / "research" / "phase10" / "derived_splits" / "english_telugu_test_30.jsonl")
    v1_leakage = check_split_leakage(v1_dev, v1_test)

    # Also check original 52/48 split inside dataset
    orig_dev = [r for r in records if r.get("split") == "dev"]
    orig_test = [r for r in records if r.get("split") == "test"]
    orig_leakage = check_split_leakage(orig_dev, orig_test)

    v2_manifest = export_corrected_split_v2(
        records,
        connected,
        repo / "research" / "phase10" / "derived_splits_v2",
        dev_ratio=0.70,
        seed=42,
    )

    out = {
        "source_dataset_sha256": sha256_file(ds_path),
        "similarity_thresholds": {
            "jaccard": SIMILARITY_JACCARD_THRESHOLD,
            "sequence_ratio": SIMILARITY_SEQ_THRESHOLD,
        },
        "exact_duplicate_groups_count": len(exact_groups),
        "exact_duplicate_groups": exact_groups,
        "near_duplicate_pairs_count": len(near_pairs),
        "near_duplicate_pairs_sample": near_pairs[:25],
        "connected_group_count": len(connected),
        "multi_intent_clusters": {k: v for k, v in connected.items() if len(v) > 1},
        "original_split_leakage": orig_leakage,
        "derived_split_v1_leakage": v1_leakage,
        "derived_split_v2_manifest": v2_manifest,
    }
    art = repo / "research" / "phase10" / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "duplicate_and_leakage_audit.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


if __name__ == "__main__":
    res = run_audit()
    print(json.dumps({
        "exact_duplicate_groups_count": res["exact_duplicate_groups_count"],
        "near_duplicate_pairs_count": res["near_duplicate_pairs_count"],
        "multi_intent_clusters": res["multi_intent_clusters"],
        "original_split_leakage_free": res["original_split_leakage"]["leakage_free"],
        "v1_leakage_free": res["derived_split_v1_leakage"]["leakage_free"],
        "v1_exact_q_overlap_count": res["derived_split_v1_leakage"]["exact_question_overlap_count"],
        "v2_leakage_free": res["derived_split_v2_manifest"]["leakage_check"]["leakage_free"],
        "v2_dev_intents": res["derived_split_v2_manifest"]["leakage_check"]["dev_intent_count"],
        "v2_test_intents": res["derived_split_v2_manifest"]["leakage_check"]["test_intent_count"],
        "v2_split_hash": res["derived_split_v2_manifest"]["split_hash"],
    }, indent=2))
