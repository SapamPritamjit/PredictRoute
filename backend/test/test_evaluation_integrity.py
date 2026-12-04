from __future__ import annotations

import numpy as np

from backend.evaluation_integrity import (
    HOLDOUT_DATES,
    make_evaluation_timestamps,
    route_overlap_details,
    time_of_day_bucket,
    two_way_cluster_bootstrap_ci,
    win_loss_tie_summary,
)
from backend.rolling_origin_evaluation import temporal_features_for_origin


def test_route_overlap_uses_actual_union_of_segment_sets():
    details = route_overlap_details({1, 2, 3}, {2, 3, 4, 5})

    assert details["shared_count"] == 2
    assert details["union_count"] == 5
    assert details["shared_pct"] == 40.0
    assert details["shared_segments"] == [2, 3]


def test_empty_routes_have_defined_identical_overlap():
    assert route_overlap_details([], [])['shared_pct'] == 100.0


def test_win_rate_excludes_ties_but_reports_them_separately():
    summary = win_loss_tie_summary(["congestion", "distance", "tie", "congestion"])

    assert summary == {
        "wins": 2,
        "losses": 1,
        "ties": 1,
        "decisive_cases": 3,
        "win_rate_pct": 200.0 / 3.0,
    }


def test_time_of_day_boundaries_are_explicit():
    expected = {
        0: "night", 5: "night", 6: "morning", 11: "morning",
        12: "midday", 16: "midday", 17: "evening_rush",
        20: "evening_rush", 21: "night", 23: "night",
    }
    assert {hour: time_of_day_bucket(hour) for hour in expected} == expected
    assert time_of_day_bucket(3) == "night"


def test_holdout_timestamps_are_after_train_and_validation():
    timestamps = make_evaluation_timestamps()

    assert {row["date"] for row in timestamps} == set(HOLDOUT_DATES)
    assert len(timestamps) == 10
    assert all(row["date"] > "2024-08-28" for row in timestamps)
    assert all(row["period"] == "night" for row in timestamps if row["hour"] == 3)
    assert [row["day"] for row in timestamps[:5]] == ["Thu"] * 5
    assert [row["day"] for row in timestamps[5:]] == ["Fri"] * 5


def test_two_way_cluster_bootstrap_is_deterministic_and_counts_clusters():
    values = [1.0, 3.0, 2.0, 6.0]
    dates = ["d1", "d1", "d2", "d2"]
    od_pairs = [(1, 2), (3, 4), (1, 2), (3, 4)]

    result = two_way_cluster_bootstrap_ci(
        values, dates, od_pairs, n_bootstrap=100, seed=5
    )
    again = two_way_cluster_bootstrap_ci(
        values, dates, od_pairs, n_bootstrap=100, seed=5
    )

    assert result == again
    assert result["point"] == 3.0
    assert result["clusters_a"] == 2
    assert result["clusters_b"] == 2
    assert result["n"] == 4


def test_temporal_features_ignore_current_and_future_observations():
    grid = np.arange(3 * 12 * 24, dtype=np.float32).reshape(3, 12 * 24)
    day_of_weeks = np.asarray([0, 1, 2, 3, 4, 5, 6, 0, 1, 2, 3, 4])
    segment_median = np.asarray([10.0, 20.0, 30.0], dtype=np.float32)
    origin_day = 8
    origin_hour = 2
    dow = int(day_of_weeks[origin_day])

    before = temporal_features_for_origin(
        grid, origin_day, origin_hour, dow, day_of_weeks, segment_median
    )
    changed_future = grid.copy()
    changed_future[:, origin_day * 24 + origin_hour:] += 1_000_000
    after = temporal_features_for_origin(
        changed_future, origin_day, origin_hour, dow, day_of_weeks, segment_median
    )

    assert before.keys() == after.keys()
    for name in before:
        np.testing.assert_array_equal(before[name], after[name])
    np.testing.assert_array_equal(
        before["prev_day_density"], grid[:, origin_day * 24 + origin_hour - 24]
    )
    np.testing.assert_array_equal(
        before["prev_week_density"], grid[:, origin_day * 24 + origin_hour - 168]
    )
