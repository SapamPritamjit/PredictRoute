"""Regression coverage for the Lotus Temple Road to Connaught Place route."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pandas as pd
import pytest
from fastapi import HTTPException

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import backend.api as api_module  # noqa: E402
from backend.api import (  # noqa: E402
    DEST_FALLBACK_RADIUS_M,
    SNAP_RADIUS_M,
    RouteRequest,
    _find_nearest_node,
    _snap_coordinate,
)
from backend.route import load_graph  # noqa: E402

LOTUS_TEMPLE_CENTRE = (28.5535, 77.2588)
LOTUS_TEMPLE_ROAD = (28.5497028, 77.2585025)
CONNAUGHT_PLACE = (28.6315, 77.2167)
DEPARTURE = "2024-08-27 08:00"


@pytest.fixture
def route_runtime(monkeypatch):
    """Use the real road graph with deterministic, positive test weights."""
    graph = load_graph()
    observed_segment_ids = (
        graph.edges_df.loc[
            graph.edges_df["edge_type"] == "observed", "segment_id"
        ]
        .drop_duplicates()
        .astype("int64")
    )
    snapshot = pd.DataFrame({
        "segmentId": observed_segment_ids,
        "clipped_ratio": 1.0,
    })

    predict_snapshot_module = importlib.import_module("backend.predict_snapshot")
    monkeypatch.setattr(api_module, "_graph", graph)
    monkeypatch.setattr(api_module, "_stack", object())
    monkeypatch.setattr(api_module, "_tomtom_client", None)
    monkeypatch.setattr(api_module, "_road_geometry_store", None)
    monkeypatch.setattr(
        predict_snapshot_module,
        "predict_snapshot",
        lambda *_args, **_kwargs: (snapshot, {"timing": {}}),
    )
    return graph


def test_landmark_centre_stays_outside_the_unchanged_origin_snap_limit(route_runtime):
    graph = route_runtime
    assert SNAP_RADIUS_M == 400.0

    _, distance_m = _find_nearest_node(*LOTUS_TEMPLE_CENTRE, graph)
    assert distance_m > SNAP_RADIUS_M

    with pytest.raises(HTTPException) as error:
        _snap_coordinate(*LOTUS_TEMPLE_CENTRE, "Origin", graph)

    assert error.value.status_code == 400
    assert "400 m snap radius" in error.value.detail


def test_lotus_temple_road_selection_routes_to_connaught_place(route_runtime):
    graph = route_runtime
    origin_node, origin_distance_m, *_ = _snap_coordinate(
        *LOTUS_TEMPLE_ROAD, "Origin", graph
    )
    destination_node, destination_distance_m, *_ = _snap_coordinate(
        *CONNAUGHT_PLACE,
        "Destination",
        graph,
        fallback_radius=DEST_FALLBACK_RADIUS_M,
    )
    assert origin_distance_m < SNAP_RADIUS_M
    assert destination_distance_m <= SNAP_RADIUS_M
    assert origin_node in graph.scc_nodes
    assert destination_node in graph.scc_nodes

    response = api_module.post_route(RouteRequest(
        origin_lat=LOTUS_TEMPLE_ROAD[0],
        origin_lon=LOTUS_TEMPLE_ROAD[1],
        dest_lat=CONNAUGHT_PLACE[0],
        dest_lon=CONNAUGHT_PLACE[1],
        departure_datetime=DEPARTURE,
        mode="replay",
    ))

    assert response["status"] == "success"
    assert response["origin_snap_distance_m"] == pytest.approx(origin_distance_m)
    assert response["originSnapFallback"] is False
    assert response["route"]
    assert response["route_options"]
