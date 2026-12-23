from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import subprocess
import sys
from typing import Any
import urllib.error
import urllib.request

from .dataset_loader import sha256_file
from .error_categorizer import failure_distribution
from .metrics import compute_metrics


@dataclass(frozen=True)
class ExperimentConfig:
    experiment_id: str
    ablation_mode: str  # full | no_multilingual_norm | no_schema_linking | no_relationship_intel | no_query_ir | no_conversation_updates | prompt_only_baseline
    model_name: str = "qwen2.5:1.5b"
    ollama_base_url: str = "http://localhost:11434"
    temperature: float = 0.0
    num_ctx: int = 4096
    seed: int = 42
    prompt_version: str = "phase7_1"
    allow_sql_validation_bypass: bool = False  # Strictly forbidden!


VALID_ABLATION_MODES = frozenset({
    "full",
    "no_multilingual_norm",
    "no_schema_linking",
    "no_relationship_intel",
    "no_query_ir",
    "no_conversation_updates",
    "prompt_only_baseline",
})


def _git_value(args: list[str]) -> str:
    try:
        out = subprocess.check_output(["git", *args], text=True, stderr=subprocess.DEVNULL).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


def check_ollama_availability(base_url: str = "http://localhost:11434", model_name: str = "qwen2.5:1.5b", timeout: float = 3.0) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = data.get("models", [])
        match = next((m for m in models if isinstance(m, dict) and m.get("name") == model_name), None)
        return {
            "connected": True,
            "model_available": match is not None,
            "model": model_name,
            "model_digest": (match or {}).get("digest"),
            "error": None if match else f"Model '{model_name}' not found in Ollama.",
        }
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        return {
            "connected": False,
            "model_available": False,
            "model": model_name,
            "model_digest": None,
            "error": str(exc),
        }


def build_reproducibility_manifest(
    config: ExperimentConfig,
    *,
    dataset_path: str | Path,
    split_hash: str | None = None,
    schema_version: str = "v1",
    db_version: str = "sqlite3",
    ollama_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if config.ablation_mode not in VALID_ABLATION_MODES:
        raise ValueError(f"Unsupported ablation_mode: {config.ablation_mode}")
    if config.allow_sql_validation_bypass:
        raise ValueError("SQL validation bypass is strictly forbidden in all experimental modes.")

    ds = Path(dataset_path)
    return {
        "experiment_id": config.experiment_id,
        "ablation_mode": config.ablation_mode,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": _git_value(["rev-parse", "HEAD"]),
        "git_branch": _git_value(["rev-parse", "--abbrev-ref", "HEAD"]),
        "dataset_path": str(ds.name),
        "dataset_sha256": sha256_file(ds) if ds.exists() else None,
        "split_hash": split_hash,
        "model_tag": config.model_name,
        "model_digest": (ollama_status or {}).get("model_digest"),
        "generation_settings": {
            "temperature": config.temperature,
            "num_ctx": config.num_ctx,
            "seed": config.seed,
            "prompt_version": config.prompt_version,
        },
        "database_version": db_version,
        "schema_version": schema_version,
        "evaluation_script_version": "phase10_v1",
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "processor": platform.processor(),
        "sql_security_validation_enabled": True,
        "ollama_status": ollama_status or {"connected": False, "model_available": False},
    }


def export_experiment_outputs(
    output_dir: str | Path,
    manifest: dict[str, Any],
    raw_records: list[dict[str, Any]],
) -> dict[str, str]:
    """Save reproducibility manifest, raw generations JSONL, and derived metrics separately."""
    out = Path(output_dir) / manifest["experiment_id"]
    out.mkdir(parents=True, exist_ok=True)

    manifest_path = out / "manifest.json"
    raw_path = out / "raw_records.jsonl"
    metrics_path = out / "derived_metrics.json"
    errors_path = out / "failure_distribution.json"

    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    with open(raw_path, "w", encoding="utf-8") as fh:
        for rec in raw_records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    metrics_path.write_text(json.dumps(compute_metrics(raw_records), indent=2), encoding="utf-8")
    errors_path.write_text(json.dumps(failure_distribution(raw_records), indent=2), encoding="utf-8")
    return {
        "manifest": str(manifest_path),
        "raw_records": str(raw_path),
        "derived_metrics": str(metrics_path),
        "failure_distribution": str(errors_path),
    }


def build_prompt_only_baseline_prompt(question: str, schema_text: str) -> str:
    """
    Fair prompt-only baseline prompt (NO QueryIR, NO schema linking hints,
    NO multilingual normalization, NO relationship planning).
    """
    return (
        "You are an expert SQLite SQL generator.\n"
        "Translate the user question into a single read-only SQLite SELECT query.\n"
        "Return SQL only, without explanations or markdown.\n\n"
        f"DATABASE SCHEMA:\n{schema_text}\n\n"
        f"QUESTION:\n{question}\n\n"
        "SQL:"
    )


def require_live_ollama_or_raise(config: ExperimentConfig) -> dict[str, Any]:
    """Refuse to run fake/mocked inference in live experiment mode."""
    status = check_ollama_availability(config.ollama_base_url, config.model_name)
    if not (status["connected"] and status["model_available"]):
        raise RuntimeError(
            f"Live Qwen evaluation blocked: Ollama unavailable or model '{config.model_name}' missing "
            f"({status.get('error')}). Do NOT substitute FakeLLM for live research results."
        )
    return status
