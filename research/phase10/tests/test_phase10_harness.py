"""
Synthetic UNIT TESTS for the Phase 10 research evaluation harness.

IMPORTANT: These tests validate dataset loading, split hygiene, SQL/result
comparison, clustered bootstrap CIs, McNemar exact tests, error categorization,
metrics integrity, reproducibility manifests, and annotation workbook generation.
They do NOT constitute live-model evaluation results.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

from openpyxl import load_workbook

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from research.phase10.benchmark_adapters import build_spider_record_template, describe_benchmarks
from research.phase10.build_annotation_workbook import build_annotation_files
from research.phase10.dataset_loader import (
    export_versioned_split,
    load_jsonl,
    make_grouped_stratified_split,
    verify_split_leakage,
)
from research.phase10.error_categorizer import categorize_failure, failure_distribution
from research.phase10.experiment_runner import (
    ExperimentConfig,
    build_prompt_only_baseline_prompt,
    build_reproducibility_manifest,
    export_experiment_outputs,
)
from research.phase10.metrics import compute_metrics
from research.phase10.sql_comparator import compare_results, query_requires_order, schema_linking_prf1, sql_exact_match
from research.phase10.statistics import clustered_bootstrap_ci_95, mcnemar_exact_test, wilson_ci_95


class TestPhase10Harness(unittest.TestCase):
    def test_dataset_loader_and_grouped_split_zero_leakage(self):
        ds_path = REPO_ROOT / "backend" / "evaluation" / "datasets" / "english_telugu_nl2sql.jsonl"
        records = load_jsonl(ds_path)
        self.assertEqual(len(records), 400)
        leak = verify_split_leakage(records)
        self.assertTrue(leak["leakage_free"])

        plan = make_grouped_stratified_split(records, dev_ratio=0.70, seed=42)
        self.assertEqual(plan["dev_intent_count"] + plan["test_intent_count"], 100)
        self.assertEqual(set(plan["dev_intents"]) & set(plan["test_intents"]), set())

        with tempfile.TemporaryDirectory() as tmp:
            manifest = export_versioned_split(records, tmp, dev_ratio=0.70, seed=42)
            self.assertEqual(manifest["dev_record_count"] + manifest["test_record_count"], 400)

    def test_sql_comparator_handles_nulls_floats_dupes_and_order(self):
        self.assertTrue(sql_exact_match("select * from students where marks > 60;", "SELECT * FROM students WHERE marks > 60"))
        self.assertTrue(query_requires_order("SELECT name FROM students ORDER BY marks DESC"))
        self.assertFalse(query_requires_order("SELECT name FROM students WHERE marks > 60"))

        self.assertTrue(compare_results([], [])["match"])
        self.assertTrue(
            compare_results(
                [{"a": 1, "b": 2.0000001}, {"a": None, "b": 3.0}],
                [{"a": None, "b": 3.0}, {"a": 1, "b": 2.0}],
                order_sensitive=False,
            )["match"]
        )
        # Order-sensitive rejects swapped rows
        self.assertFalse(
            compare_results(
                [{"id": 2}, {"id": 1}],
                [{"id": 1}, {"id": 2}],
                order_sensitive=True,
            )["match"]
        )
        # Duplicates respected in multiset
        self.assertFalse(
            compare_results(
                [{"id": 1}, {"id": 1}],
                [{"id": 1}, {"id": 2}],
                order_sensitive=False,
            )["match"]
        )
        # Column mismatch caught
        self.assertFalse(
            compare_results([{"x": 1}], [{"y": 1}], strict_columns=True)["match"]
        )
        prf = schema_linking_prf1(["students", "orders"], ["students", "customers"])
        self.assertEqual(prf, {"precision": 0.5, "recall": 0.5, "f1": 0.5})

    def test_statistics_wilson_clustered_bootstrap_and_mcnemar(self):
        w = wilson_ci_95(20, 24)
        self.assertEqual(w["n"], 24)
        self.assertTrue(0.6 < w["ci_low"] < w["p"] < w["ci_high"] < 1.0)

        synth = []
        for i in range(20):
            ok = i < 15
            for lang in ("en", "te", "mixed", "transliterated_te"):
                synth.append({"intent_id": f"i{i}", "language": lang, "semantic_accurate": ok})
        boot = clustered_bootstrap_ci_95(synth, n_resamples=300, seed=7)
        self.assertEqual(boot["n_clusters"], 20)
        self.assertEqual(boot["n_observations"], 80)
        self.assertEqual(boot["estimate"], 0.75)

        mc = mcnemar_exact_test([True, True, False, True, False, True], [False, True, False, False, False, False])
        self.assertEqual(mc["a_only_correct"], 3)
        self.assertEqual(mc["b_only_correct"], 0)
        self.assertAlmostEqual(mc["p_value_two_sided"], 0.25, places=6)

    def test_metrics_never_count_validation_rejected_as_accurate(self):
        records = [
            {
                "id": "r1",
                "intent_id": "i1",
                "language": "en",
                "expected_language": "en",
                "detected_language": "en",
                "normalization_ok": True,
                "expected_sql": "SELECT * FROM t",
                "generated_sql": "SELECT * FROM t",
                "syntax_valid": True,
                "gate_accepted": True,
                "validation_rejected": False,
                "execution_ok": True,
                "semantic_accurate": True,
                "inference_latency_s": 2.0,
                "e2e_latency_s": 2.4,
            },
            {
                "id": "r2",
                "intent_id": "i2",
                "language": "te",
                "expected_language": "te",
                "detected_language": "te",
                "normalization_ok": True,
                "expected_sql": "SELECT region FROM sales GROUP BY region HAVING SUM(amount) > 100",
                "generated_sql": "SELECT region FROM sales WHERE amount > 100",
                "syntax_valid": True,
                "gate_accepted": True,  # Even if caller passes True, rejected overrides!
                "validation_rejected": True,
                "validation_reason": "Missing HAVING clause",
                "execution_ok": True,
                "semantic_accurate": True,
                "inference_latency_s": 3.0,
                "e2e_latency_s": 3.5,
            },
        ]
        m = compute_metrics(records)
        self.assertEqual(m["valid_sql_rate"]["numerator"], 2)
        self.assertEqual(m["validation_acceptance_rate"]["numerator"], 1)
        self.assertEqual(m["semantic_execution_accuracy"]["numerator"], 1)
        self.assertEqual(m["semantic_execution_accuracy"]["denominator"], 2)

        finfo = categorize_failure(records[1])
        self.assertEqual(finfo["category"], "where_having_confusion")
        fdist = failure_distribution(records)
        self.assertEqual(fdist["total_failures"], 1)

    def test_experiment_manifest_forbids_validation_bypass_and_exports(self):
        ds_path = REPO_ROOT / "backend" / "evaluation" / "datasets" / "english_telugu_nl2sql.jsonl"
        with self.assertRaises(ValueError):
            build_reproducibility_manifest(
                ExperimentConfig(experiment_id="bad", ablation_mode="full", allow_sql_validation_bypass=True),
                dataset_path=ds_path,
            )

        manifest = build_reproducibility_manifest(
            ExperimentConfig(experiment_id="harness_smoke", ablation_mode="prompt_only_baseline"),
            dataset_path=ds_path,
        )
        self.assertTrue(manifest["sql_security_validation_enabled"])
        self.assertIn("QUESTION:", build_prompt_only_baseline_prompt("hi", "t(id)"))

        with tempfile.TemporaryDirectory() as tmp:
            paths = export_experiment_outputs(tmp, manifest, [])
            for p in paths.values():
                self.assertTrue(Path(p).exists())

    def test_annotation_workbook_preserves_unreviewed_status(self):
        ds_path = REPO_ROOT / "backend" / "evaluation" / "datasets" / "english_telugu_nl2sql.jsonl"
        with tempfile.TemporaryDirectory() as tmp:
            info = build_annotation_files(ds_path, tmp)
            self.assertEqual(info["record_count"], 400)
            wb = load_workbook(info["xlsx_path"])
            ws = wb["Annotations"]
            self.assertEqual(ws.max_row, 401)
            decisions = {ws.cell(row=r, column=17).value for r in range(2, 402)}
            self.assertEqual(decisions, {"unreviewed"})

    def test_benchmark_catalog_and_spider_adapter(self):
        catalog = describe_benchmarks()
        self.assertEqual(len(catalog), 5)
        rec = build_spider_record_template({"db_id": "concert_singer", "question": "How many singers?", "query": "SELECT count(*) FROM singer"})
        self.assertEqual(rec["validation_status"], "official_benchmark")
        self.assertEqual(rec["schema"], "concert_singer")


if __name__ == "__main__":
    unittest.main()
