"""Shared, evaluation-only integrity helpers for R5/R6.

These helpers do not alter routing objectives or the production prediction
stack. Bootstrap intervals are two-way pigeonhole intervals over dates and
OD pairs; with very few dates they are descriptive, not reliable population
inference.
"""
from __future__ import annotations

from datetime import date
from typing import Iterable, Sequence

import numpy as np
import pandas as pd


HOLDOUT_DATES = ("2024-08-29", "2024-08-30")
HOLDOUT_HOURS = (3, 8, 12, 17, 22)
TRAIN_END = "2024-08-24"
VALIDATION_DATES = ("2024-08-25", "2024-08-26", "2024-08-27", "2024-08-28")
FESTIVAL_DATES = frozenset(("2024-08-15", "2024-08-19", "2024-08-26"))


def time_of_day_bucket(hour: int) -> str:
    """Return the explicit, non-overlapping traffic time-of-day bucket."""
    hour = int(hour)
    if not 0 <= hour <= 23:
        raise ValueError(f"hour must be in [0, 23], got {hour}")
    if hour <= 5 or hour >= 21:
        return "night"
    if hour <= 11:
        return "morning"
    if hour <= 16:
        return "midday"
    return "evening_rush"


def make_evaluation_timestamps(
    dates: Sequence[str] = HOLDOUT_DATES,
    hours: Sequence[int] = HOLDOUT_HOURS,
) -> list[dict]:
    """Build deterministic timestamp selectors with calendar fields."""
    rows = []
    for date_text in dates:
        day = date.fromisoformat(date_text)
        for hour in hours:
            hour = int(hour)
            if not 0 <= hour <= 23:
                raise ValueError(f"hour must be in [0, 23], got {hour}")
            rows.append({
                "dt": f"{date_text} {hour:02d}:00",
                "date": date_text,
                "hour": hour,
                "day": day.strftime("%a"),
                "we": day.weekday() >= 5,
                "fest": date_text in FESTIVAL_DATES,
                "period": time_of_day_bucket(hour),
            })
    return rows


def win_loss_tie_summary(winners: Iterable[str]) -> dict:
    """Count wins/losses/ties and compute win rate only among decisive cases."""
    values = list(winners)
    wins = values.count("congestion")
    losses = values.count("distance")
    ties = values.count("tie")
    decisive = wins + losses
    return {
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "decisive_cases": decisive,
        "win_rate_pct": 100.0 * wins / decisive if decisive else 0.0,
    }


def route_overlap_details(route_a: Iterable, route_b: Iterable) -> dict:
    """Return Jaccard overlap details for two routes' segment-ID sets."""
    segments_a = set(route_a)
    segments_b = set(route_b)
    shared = segments_a & segments_b
    union = segments_a | segments_b
    # The empty/empty case is identical by definition; normal route evaluations
    # exclude origin==destination and therefore do not rely on this convention.
    pct = 100.0 if not union else 100.0 * len(shared) / len(union)
    return {
        "shared_pct": pct,
        "shared_segments": sorted(shared),
        "route_a_segments": sorted(segments_a),
        "route_b_segments": sorted(segments_b),
        "shared_count": len(shared),
        "union_count": len(union),
    }


def _factorize_clusters(labels: Sequence) -> tuple[np.ndarray, int]:
    codes, uniques = pd.factorize(pd.Series(list(labels), dtype="object"), sort=True)
    if np.any(codes < 0):
        raise ValueError("cluster labels cannot be missing")
    return codes.astype(np.int64, copy=False), len(uniques)


def two_way_cluster_bootstrap_ci(
    values: Sequence[float] | np.ndarray,
    cluster_a: Sequence,
    cluster_b: Sequence,
    *,
    n_bootstrap: int = 2_000,
    seed: int = 42,
    confidence: float = 0.95,
    cluster_a_name: str = "cluster_a",
    cluster_b_name: str = "cluster_b",
) -> dict:
    """Pigeonhole bootstrap CI for a mean with two crossed cluster axes.

    Each replicate independently samples clusters on both axes with
    replacement. A row receives the product of its sampled cluster
    multiplicities. This preserves dependence among rows sharing either date
    or OD pair, unlike row-wise resampling.
    """
    values_array = np.asarray(values, dtype=np.float64)
    if values_array.ndim != 1 or not len(values_array):
        raise ValueError("values must be a non-empty one-dimensional sequence")
    if len(cluster_a) != len(values_array) or len(cluster_b) != len(values_array):
        raise ValueError("values and cluster arrays must have equal lengths")
    if not np.isfinite(values_array).all():
        raise ValueError("values must all be finite")
    if n_bootstrap < 1:
        raise ValueError("n_bootstrap must be positive")
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1")

    codes_a, n_a = _factorize_clusters(cluster_a)
    codes_b, n_b = _factorize_clusters(cluster_b)
    rng = np.random.RandomState(seed)
    draws = np.empty(n_bootstrap, dtype=np.float64)
    completed = 0
    attempts = 0
    max_attempts = max(n_bootstrap * 10, n_bootstrap + 100)

    while completed < n_bootstrap and attempts < max_attempts:
        attempts += 1
        count_a = np.bincount(rng.randint(n_a, size=n_a), minlength=n_a)
        count_b = np.bincount(rng.randint(n_b, size=n_b), minlength=n_b)
        weights = count_a[codes_a] * count_b[codes_b]
        total_weight = weights.sum()
        if total_weight:
            draws[completed] = np.dot(values_array, weights) / total_weight
            completed += 1

    if completed != n_bootstrap:
        raise RuntimeError("could not generate enough non-empty cluster bootstrap replicates")

    alpha = (1.0 - confidence) / 2.0
    return {
        "point": float(values_array.mean()),
        "ci": [float(np.quantile(draws, alpha)), float(np.quantile(draws, 1.0 - alpha))],
        "n": int(len(values_array)),
        "clusters_a": int(n_a),
        "clusters_b": int(n_b),
        "bootstrap_n": int(n_bootstrap),
        "seed": int(seed),
        "method": f"two-way pigeonhole bootstrap; resample {cluster_a_name} and {cluster_b_name} clusters independently",
    }
