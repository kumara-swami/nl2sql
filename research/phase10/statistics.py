from __future__ import annotations

from collections import defaultdict
import math
import random
from typing import Any


def wilson_ci_95(successes: int, n: int, z: float = 1.959964) -> dict[str, float | int | None]:
    """Wilson score 95% confidence interval for a binomial proportion."""
    if n <= 0:
        return {"n": 0, "k": 0, "p": None, "ci_low": None, "ci_high": None, "method": "wilson_95"}
    p = successes / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2 * n)) / denom
    half = (z * math.sqrt((p * (1 - p) + (z * z) / (4 * n)) / n)) / denom
    return {
        "n": n,
        "k": successes,
        "p": round(p, 4),
        "ci_low": round(max(0.0, center - half), 4),
        "ci_high": round(min(1.0, center + half), 4),
        "method": "wilson_95",
    }


def clustered_bootstrap_ci_95(
    records: list[dict[str, Any]],
    *,
    outcome_key: str = "semantic_accurate",
    cluster_key: str = "intent_id",
    n_resamples: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """
    Clustered bootstrap 95% CI grouped by canonical intent_id so four
    language translations of the same intent are NEVER treated as four
    independent semantic intents.
    """
    clusters: dict[str, list[int]] = defaultdict(list)
    for rec in records:
        val = rec.get(outcome_key)
        if val is None:
            continue
        cid = str(rec.get(cluster_key) or rec.get("id") or "")
        clusters[cid].append(1 if bool(val) else 0)

    cluster_ids = sorted(clusters.keys())
    k_clusters = len(cluster_ids)
    total_obs = sum(len(v) for v in clusters.values())
    if k_clusters == 0 or total_obs == 0:
        return {
            "n_observations": 0,
            "n_clusters": 0,
            "estimate": None,
            "ci_low": None,
            "ci_high": None,
            "method": "clustered_bootstrap_95",
        }

    point = sum(sum(v) for v in clusters.values()) / total_obs
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_resamples):
        num = 0
        den = 0
        for _ in range(k_clusters):
            chosen = clusters[rng.choice(cluster_ids)]
            num += sum(chosen)
            den += len(chosen)
        means.append(num / den if den else 0.0)
    means.sort()
    low_idx = int(0.025 * len(means))
    high_idx = min(len(means) - 1, int(0.975 * len(means)))
    return {
        "n_observations": total_obs,
        "n_clusters": k_clusters,
        "n_resamples": n_resamples,
        "seed": seed,
        "estimate": round(point, 4),
        "ci_low": round(means[low_idx], 4),
        "ci_high": round(means[high_idx], 4),
        "method": "clustered_bootstrap_95",
    }


def mcnemar_exact_test(
    outcomes_a: list[bool],
    outcomes_b: list[bool],
) -> dict[str, Any]:
    """
    Exact two-sided McNemar test for paired binary outcomes (system A vs B).
    """
    if len(outcomes_a) != len(outcomes_b):
        raise ValueError("Paired outcome lists must have identical length.")
    both_ok = both_fail = a_only = b_only = 0
    for a, b in zip(outcomes_a, outcomes_b):
        if a and b:
            both_ok += 1
        elif (not a) and (not b):
            both_fail += 1
        elif a and (not b):
            a_only += 1
        else:
            b_only += 1
    discordant = a_only + b_only
    if discordant == 0:
        p_val = 1.0
    else:
        # Exact two-sided binomial p-value under p=0.5
        k = min(a_only, b_only)
        tail = sum(math.comb(discordant, i) for i in range(k + 1)) * (0.5 ** discordant)
        p_val = min(1.0, 2.0 * tail)
    return {
        "n_pairs": len(outcomes_a),
        "both_correct": both_ok,
        "both_wrong": both_fail,
        "a_only_correct": a_only,
        "b_only_correct": b_only,
        "discordant": discordant,
        "p_value_two_sided": round(p_val, 6),
        "method": "mcnemar_exact_two_sided",
    }
