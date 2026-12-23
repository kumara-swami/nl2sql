from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BenchmarkSpec:
    name: str
    official_source: str
    version: str
    license: str
    recommended_split: str
    official_metric: str
    cpu_8gb_feasible: str
    status: str
    notes: str


BENCHMARK_CATALOG: dict[str, BenchmarkSpec] = {
    "spider_1_0": BenchmarkSpec(
        name="Spider 1.0",
        official_source="https://yale-lily.github.io/spider",
        version="1.0 (dev split)",
        license="CC BY-SA 4.0",
        recommended_split="dev (1,034 questions across 20 DBs; test split hidden/official)",
        official_metric="Exact Set Match + Test-Suite Execution Accuracy (official evaluation.py / test-suite-sql-eval)",
        cpu_8gb_feasible="Feasible for subset or full dev (~100 MB SQLite DBs; CPU runtime ~4-9h for full dev on qwen2.5:1.5b)",
        status="adapter_ready_not_downloaded",
        notes="Primary cross-domain multi-table JOIN benchmark. Do NOT mix results with Spider 2.0.",
    ),
    "spider_2_0": BenchmarkSpec(
        name="Spider 2.0",
        official_source="https://spider2-sql.github.io/",
        version="2.0 (lite / snow)",
        license="CC BY-SA 4.0",
        recommended_split="Spider 2.0-Lite (assessment only)",
        official_metric="Official Spider 2.0 execution evaluator",
        cpu_8gb_feasible="Low feasibility on 8 GB CPU laptop (enterprise cloud warehouses BigQuery/Snowflake & huge SQL contexts)",
        status="assessed_not_selected_for_cpu_host",
        notes="Incompatible task format with Spider 1.0; kept strictly separate.",
    ),
    "bird_mini_dev": BenchmarkSpec(
        name="BIRD (Mini-Dev SQLite)",
        official_source="https://bird-bench.github.io/",
        version="Mini-Dev (500 SQLite examples)",
        license="CC BY-SA 4.0",
        recommended_split="Mini-Dev SQLite subset (NOT claimed as full BIRD dev)",
        official_metric="Execution Accuracy (EX) + Valid Efficiency Score (VES)",
        cpu_8gb_feasible="Mini-Dev feasible (~0.5-1.5 GB disk); full BIRD train/dev (>30 GB DBs) infeasible on 8 GB RAM",
        status="adapter_ready_not_downloaded",
        notes="Best benchmark for noisy values & domain knowledge.",
    ),
    "cosql": BenchmarkSpec(
        name="CoSQL",
        official_source="https://yale-lily.github.io/cosql",
        version="1.0 (sql_state_tracking dev)",
        license="CC BY-SA 4.0",
        recommended_split="dev sql_state_tracking (~293 dialogues / ~1,007 turns)",
        official_metric="Question Match (QM) & Interaction Match (IM) via official evaluator",
        cpu_8gb_feasible="Feasible with Spider SQLite DBs (~100 MB); prioritize stratified dialogue subset on CPU",
        status="adapter_ready_not_downloaded",
        notes="Primary external multi-turn conversational text-to-SQL benchmark.",
    ),
    "wikisql": BenchmarkSpec(
        name="WikiSQL",
        official_source="https://github.com/salesforce/WikiSQL",
        version="1.1 (test/dev)",
        license="BSD-3-Clause",
        recommended_split="Sampled single-table dev subset (supporting baseline only)",
        official_metric="Logical Form Accuracy (LF) & Execution Accuracy (EX)",
        cpu_8gb_feasible="Highly feasible on 8 GB CPU",
        status="supporting_only_not_downloaded",
        notes="Single-table only; not primary for multi-table conversational research.",
    ),
}


def describe_benchmarks() -> list[dict[str, Any]]:
    return [
        {
            "key": key,
            "name": spec.name,
            "official_source": spec.official_source,
            "version": spec.version,
            "license": spec.license,
            "recommended_split": spec.recommended_split,
            "official_metric": spec.official_metric,
            "cpu_8gb_feasible": spec.cpu_8gb_feasible,
            "status": spec.status,
            "notes": spec.notes,
        }
        for key, spec in BENCHMARK_CATALOG.items()
    ]


def build_spider_record_template(item: dict[str, Any]) -> dict[str, Any]:
    """Convert an official Spider/CoSQL JSON entry into harness schema without altering ground truth."""
    return {
        "id": item.get("id") or f"{item.get('db_id')}_{hash(item.get('question', '')) & 0xFFFF:04x}",
        "intent_id": item.get("db_id", "unknown"),
        "schema": item.get("db_id", "unknown"),
        "language": "en",
        "split": "official_dev",
        "question": item.get("question", ""),
        "expected_sql": item.get("query", ""),
        "validation_status": "official_benchmark",
    }
