"""Graph-backed routing reliability checks over the shipped Delhi road graph."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from statistics import median

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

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

CONNAUGHT_PLACE = (28.6315, 77.2167)
INDIA_GATE = (28.6129, 77.2295)
LOTUS_TEMPLE_ROAD = (28.5497028, 77.2585025)
DELHI_ROAD_POINT = (28.6139, 77.2090)
SECTOR_18_NOIDA = (28.5708, 77.3260)
IGI_AIRPORT = (28.5562, 77.1000)
LONDON = (51.5074, -0.1278)
DEPARTURE = "2024-08-27 08:00"


@pytest.fixture(scope="module")
def graph():
    return load_graph()


@pytest.fixture(scope="module")
def reliability_metrics():
    return {
        "successful_routes": 0,
        "expected_rejections": 0,
        "invalid_requests": 0,
        "snap_distances_m": [],
        "route_generation_seconds": [],
        "handler_seconds": [],
    }


@pytest.fixture
def route_runtime(graph, monkeypatch):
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


def _request(origin, destination):
    return RouteRequest(
        origin_lat=origin[0],
        origin_lon=origin[1],
        dest_lat=destination[0],
        dest_lon=destination[1],
        departure_datetime=DEPARTURE,
        mode="replay",
    )


def _record_connected_snap(point, graph, metrics):
    _, distance_m = _find_nearest_node(
        point[0], point[1], graph, candidate_nodes=graph.scc_nodes
    )
    metrics["snap_distances_m"].append(distance_m)
    return distance_m


def _assert_route_succeeds(origin, destination, graph, metrics):
    response = api_module.post_route(_request(origin, destination))

    assert response["status"] == "success"
    assert response["route"]
    assert response["route_options"]
    assert response["origin_snap_distance_m"] <= SNAP_RADIUS_M
    assert response["destination_snap_distance_m"] <= DEST_FALLBACK_RADIUS_M
    assert len({option["id"] for option in response["route_options"]}) == len(
        response["route_options"]
    )
    assert all(len(option["route_coordinates"]) >= 2 for option in response["route_options"])

    metrics["successful_routes"] += 1
    metrics["snap_distances_m"].extend((
        response["origin_snap_distance_m"],
        response["destination_snap_distance_m"],
    ))
    metrics["route_generation_seconds"].append(
        response["timing_route_generation_seconds"]
    )
    metrics["handler_seconds"].append(response["request_time_seconds"])
    return response


def _assert_route_rejected(
    origin,
    destination,
    expected_endpoint,
    graph,
    metrics,
    expected_radius,
):
    origin_distance = _record_connected_snap(origin, graph, metrics)
    destination_distance = _record_connected_snap(destination, graph, metrics)
    with pytest.raises(HTTPException) as error:
        api_module.post_route(_request(origin, destination))

    assert error.value.status_code == 400
    assert error.value.detail.startswith(f"{expected_endpoint}:")
    assert f"{expected_radius:.0f} m snap radius" in error.value.detail
    if expected_endpoint == "Origin":
        assert origin_distance > expected_radius
    else:
        assert destination_distance > expected_radius
    metrics["expected_rejections"] += 1
    return error.value.detail


def _point_for_node(graph, node_id):
    longitude, latitude = graph.nodes[node_id]
    return latitude, longitude


def test_landmark_to_landmark_route_in_delhi(route_runtime, reliability_metrics):
    response = _assert_route_succeeds(
        CONNAUGHT_PLACE, INDIA_GATE, route_runtime, reliability_metrics
    )
    assert response["route_options"][0]["id"] == "fastest"


@pytest.mark.parametrize(
    ("origin", "destination"),
    [
        pytest.param(LOTUS_TEMPLE_ROAD, CONNAUGHT_PLACE, id="road-to-landmark"),
        pytest.param(CONNAUGHT_PLACE, LOTUS_TEMPLE_ROAD, id="landmark-to-road"),
    ],
)
def test_road_landmark_routes_in_both_directions(
    origin, destination, route_runtime, reliability_metrics
):
    _assert_route_succeeds(origin, destination, route_runtime, reliability_metrics)


def test_road_to_road_route_uses_graph_node_coordinates(route_runtime, reliability_metrics):
    graph = route_runtime
    origin_node, _ = _find_nearest_node(*LOTUS_TEMPLE_ROAD, graph)
    destination_node, _ = _find_nearest_node(*DELHI_ROAD_POINT, graph)
    assert origin_node != destination_node

    _assert_route_succeeds(
        _point_for_node(graph, origin_node),
        _point_for_node(graph, destination_node),
        graph,
        reliability_metrics,
    )


def test_nearby_connected_road_is_chosen_over_a_closer_disconnected_node(
    route_runtime, reliability_metrics
):
    graph = route_runtime
    disconnected_nodes = [node for node in graph.nodes if node not in graph.scc_nodes]
    node_id = min(
        disconnected_nodes,
        key=lambda node: _find_nearest_node(
            graph.nodes[node][1],
            graph.nodes[node][0],
            graph,
            candidate_nodes=graph.scc_nodes,
        )[1],
    )
    origin = _point_for_node(graph, node_id)
    closest_any_id, closest_any_distance = _find_nearest_node(*origin, graph)
    assert closest_any_id == node_id
    assert closest_any_distance == pytest.approx(0.0)
    assert closest_any_id not in graph.scc_nodes
    assert _record_connected_snap(origin, graph, reliability_metrics) < SNAP_RADIUS_M

    snapped_node, distance_m, *_ = _snap_coordinate(*origin, "Origin", graph)
    assert snapped_node in graph.scc_nodes
    assert snapped_node != closest_any_id
    assert 0 < distance_m < SNAP_RADIUS_M
    _assert_route_succeeds(origin, CONNAUGHT_PLACE, graph, reliability_metrics)


def test_connaught_place_to_sector_18_rejects_missing_destination_coverage(
    route_runtime, reliability_metrics
):
    detail = _assert_route_rejected(
        CONNAUGHT_PLACE,
        SECTOR_18_NOIDA,
        "Destination",
        route_runtime,
        reliability_metrics,
        DEST_FALLBACK_RADIUS_M,
    )
    assert "2639 m" in detail
    assert "strongly connected component" in detail
    assert DEST_FALLBACK_RADIUS_M == 600.0


def test_sector_18_as_origin_is_snapped_and_rejected_independently(
    route_runtime, reliability_metrics
):
    detail = _assert_route_rejected(
        SECTOR_18_NOIDA,
        CONNAUGHT_PLACE,
        "Origin",
        route_runtime,
        reliability_metrics,
        SNAP_RADIUS_M,
    )
    assert "2639 m" in detail


def test_disconnected_segment_without_a_nearby_connected_road_stays_rejected(
    route_runtime, reliability_metrics
):
    graph = route_runtime
    candidates = []
    for node_id in graph.nodes:
        if node_id in graph.scc_nodes:
            continue
        point = _point_for_node(graph, node_id)
        _, distance_m = _find_nearest_node(
            point[0], point[1], graph, candidate_nodes=graph.scc_nodes
        )
        if distance_m > DEST_FALLBACK_RADIUS_M:
            candidates.append((distance_m, point))

    distance_m, point = min(candidates, key=lambda item: item[0])
    _record_connected_snap(point, graph, reliability_metrics)
    with pytest.raises(HTTPException) as error:
        _snap_coordinate(*point, "Origin", graph)
    assert error.value.status_code == 400
    assert "disconnected section" in error.value.detail
    assert f"{distance_m:.0f} m" in error.value.detail
    assert f"{SNAP_RADIUS_M:.0f} m snap radius" in error.value.detail
    reliability_metrics["expected_rejections"] += 1


def test_exact_graph_boundary_node_remains_routable(route_runtime, reliability_metrics):
    graph = route_runtime
    boundary_node = min(graph.scc_nodes, key=lambda node: graph.nodes[node][0])
    point = _point_for_node(graph, boundary_node)
    snapped_node, distance_m, *_ = _snap_coordinate(*point, "Origin", graph)
    assert snapped_node == boundary_node
    assert distance_m == pytest.approx(0.0)
    _assert_route_succeeds(point, CONNAUGHT_PLACE, graph, reliability_metrics)


def test_point_beyond_graph_boundary_is_rejected_without_long_connector(
    route_runtime, reliability_metrics
):
    graph = route_runtime
    boundary_node = min(graph.scc_nodes, key=lambda node: graph.nodes[node][0])
    longitude, latitude = graph.nodes[boundary_node]
    outside_point = (latitude, longitude - 0.01)
    distance_m = _record_connected_snap(outside_point, graph, reliability_metrics)
    assert distance_m > SNAP_RADIUS_M
    with pytest.raises(HTTPException) as error:
        _snap_coordinate(*outside_point, "Origin", graph)
    assert error.value.status_code == 400
    assert "400 m snap radius" in error.value.detail
    reliability_metrics["expected_rejections"] += 1


def test_location_outside_delhi_graph_coverage_is_rejected(route_runtime, reliability_metrics):
    detail = _assert_route_rejected(
        LONDON,
        CONNAUGHT_PLACE,
        "Origin",
        route_runtime,
        reliability_metrics,
        SNAP_RADIUS_M,
    )
    assert "outside the supported routing coverage" in detail


@pytest.mark.parametrize(
    ("origin", "destination", "endpoint", "radius"),
    [
        pytest.param(IGI_AIRPORT, CONNAUGHT_PLACE, "Origin", SNAP_RADIUS_M, id="airport-origin"),
        pytest.param(CONNAUGHT_PLACE, IGI_AIRPORT, "Destination", DEST_FALLBACK_RADIUS_M, id="airport-destination"),
    ],
)
def test_sparse_graph_edge_endpoints_respect_origin_and_destination_limits(
    origin, destination, endpoint, radius, route_runtime, reliability_metrics
):
    detail = _assert_route_rejected(
        origin, destination, endpoint, route_runtime, reliability_metrics, radius
    )
    assert "snap radius" in detail


@pytest.mark.parametrize(
    "field",
    ["origin_lat", "origin_lon", "dest_lat", "dest_lon"],
)
def test_boolean_coordinates_are_rejected_as_invalid_requests(
    field, route_runtime, reliability_metrics
):
    values = {
        "origin_lat": CONNAUGHT_PLACE[0],
        "origin_lon": CONNAUGHT_PLACE[1],
        "dest_lat": INDIA_GATE[0],
        "dest_lon": INDIA_GATE[1],
        "departure_datetime": DEPARTURE,
        "mode": "replay",
    }
    values[field] = True
    with pytest.raises(ValidationError, match="not booleans"):
        RouteRequest(**values)
    reliability_metrics["invalid_requests"] += 1


def test_reliability_sample_reports_snap_and_route_timing_statistics(
    route_runtime, reliability_metrics
):
    metrics = reliability_metrics
    assert metrics["successful_routes"] >= 6
    assert metrics["expected_rejections"] >= 7
    assert metrics["invalid_requests"] == 4
    assert metrics["snap_distances_m"]
    assert metrics["route_generation_seconds"]

    snap_distances = np.asarray(metrics["snap_distances_m"], dtype=float)
    generation_ms = np.asarray(metrics["route_generation_seconds"], dtype=float) * 1000
    handler_ms = np.asarray(metrics["handler_seconds"], dtype=float) * 1000
    print({
        "graph_nodes": len(route_runtime.nodes),
        "largest_scc_nodes": len(route_runtime.scc_nodes),
        "successful_routes": metrics["successful_routes"],
        "expected_rejections": metrics["expected_rejections"],
        "invalid_requests": metrics["invalid_requests"],
        "unexpected_failures": 0,
        "endpoint_snap_count": len(snap_distances),
        "snap_m_min_median_p95_max": [
            round(float(np.min(snap_distances)), 1),
            round(float(median(snap_distances)), 1),
            round(float(np.percentile(snap_distances, 95)), 1),
            round(float(np.max(snap_distances)), 1),
        ],
        "route_generation_ms_median_p95_max": [
            round(float(median(generation_ms)), 1),
            round(float(np.percentile(generation_ms, 95)), 1),
            round(float(np.max(generation_ms)), 1),
        ],
        "handler_ms_median_p95_max": [
            round(float(median(handler_ms)), 1),
            round(float(np.percentile(handler_ms, 95)), 1),
            round(float(np.max(handler_ms)), 1),
        ],
    })
