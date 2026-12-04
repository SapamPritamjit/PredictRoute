"""Tests for multiple route comparison (PLAN-20261129-01).

Synthetic graphs only: no model artifacts, no graph files, no network.

Covers:
  1. Fastest / Shortest / Least-congested objective selection
  2. Duplicate-route elimination (no fabricated alternatives)
  3. ETA always derived from weight_seconds
  4. Unreachable destination propagation
  5. Invalid (non-positive / non-finite) edge costs
  6. API route_options response + legacy field compatibility
  7. Ordered [lat, lon] route coordinate reconstruction
  8. Routing ValueError -> HTTP 400 regression (protects test_api.py)
  9. Optimization cost units per objective
  10. Predicted travel time / ETA basis
  11. Timing field semantics and legacy-field preservation
"""
from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from backend.route import (  # noqa: E402
    C0,
    WEIGHT_SNAPSHOT_WARNING,
    GraphArtifacts,
    WeightedEdge,
    _least_congested_edge_cost,
    build_route_coordinates,
    dijkstra,
    generate_route_options,
)

# node_id -> (lon, lat) — same layout as GraphArtifacts.nodes
NODES = {
    0: (77.2000, 28.6000),
    1: (77.2010, 28.6000),
    2: (77.2000, 28.6010),
    3: (77.1990, 28.6000),
    4: (77.2020, 28.6000),
}

DEPARTURE = "2024-08-27 08:00"
MODE = "replay"


# ── Synthetic graph helpers ──────────────────────────────────────
def _make_edge(
    edge_key: str,
    segment_id: int,
    from_node: int,
    to_node: int,
    distance_m: float,
    speed_kmh: float,
    ratio: float,
) -> WeightedEdge:
    free_flow_seconds = distance_m / (speed_kmh / 3.6)
    return WeightedEdge(
        edge_key=edge_key,
        segment_id=segment_id,
        parent_segment_id=segment_id,
        from_node=from_node,
        to_node=to_node,
        distance_m=distance_m,
        speedLimit_kmh=speed_kmh,
        frc=3,
        streetName="Test Road",
        edge_type="observed",
        clipped_ratio=ratio,
        weight_seconds=free_flow_seconds * ratio,
    )


def _three_path_edges() -> list[WeightedEdge]:
    """Three distinct 0 -> 4 paths with different objectives.

    Path A (fastest): 0 -> 1 -> 4, 1000 m @ 50 km/h, ratio 2.0
        weight 144 + 144 = 288 s, distance 2000 m
    Path B (shortest): 0 -> 2 -> 4, 800 m @ 50 km/h, ratio 3.0
        weight 172.8 + 172.8 = 345.6 s, distance 1600 m
    Path C (least congested): 0 -> 3 -> 4, 3000 m @ 30 km/h, ratio 1.0
        weight 360 + 360 = 720 s, distance 6000 m
    """
    return [
        _make_edge("e01", 101, 0, 1, 1000.0, 50.0, 2.0),
        _make_edge("e14", 102, 1, 4, 1000.0, 50.0, 2.0),
        _make_edge("e02", 201, 0, 2, 800.0, 50.0, 3.0),
        _make_edge("e24", 202, 2, 4, 800.0, 50.0, 3.0),
        _make_edge("e03", 301, 0, 3, 3000.0, 30.0, 1.0),
        _make_edge("e34", 302, 3, 4, 3000.0, 30.0, 1.0),
    ]


def _adjacency(edges: list[WeightedEdge]) -> dict[int, list[WeightedEdge]]:
    adj: dict[int, list[WeightedEdge]] = {}
    for edge in edges:
        adj.setdefault(edge.from_node, []).append(edge)
    return adj


def _graph(
    edges: list[WeightedEdge] | None = None,
    nodes: dict | None = None,
) -> GraphArtifacts:
    nodes = nodes if nodes is not None else NODES
    edges_df = pd.DataFrame() if edges is None else _edges_dataframe(edges)
    return GraphArtifacts(
        nodes=nodes,
        edges_df=edges_df,
        adjacency={},
        scc_nodes=set(nodes.keys()),
        metadata={},
    )


def _edges_dataframe(edges: list[WeightedEdge]) -> pd.DataFrame:
    return pd.DataFrame([
        {
            "edge_key": e.edge_key,
            "segment_id": e.segment_id,
            "parent_segment_id": e.parent_segment_id,
            "from_node": e.from_node,
            "to_node": e.to_node,
            "distance": e.distance_m,
            "speedLimit": e.speedLimit_kmh,
            "frc": e.frc,
            "streetName": e.streetName,
            "edge_type": e.edge_type,
        }
        for e in edges
    ])


def _snapshot(edges: list[WeightedEdge]) -> pd.DataFrame:
    return pd.DataFrame({
        "segmentId": [e.segment_id for e in edges],
        "clipped_ratio": [e.clipped_ratio for e in edges],
    })


@pytest.fixture()
def three_path_graph():
    edges = _three_path_edges()
    return _graph(edges), _adjacency(edges)


# ── 1-3. Objective selection + ETA basis ─────────────────────────
class TestRouteObjectives:
    def test_returns_three_unique_options_in_objective_order(self, three_path_graph):
        graph, adj = three_path_graph
        options = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)

        assert [o.option_id for o in options] == [
            "fastest", "shortest", "least_congested",
        ]
        assert [o.label for o in options] == [
            "Fastest", "Shortest", "Least congested",
        ]
        assert [o.objective for o in options] == [
            "predicted_travel_time", "distance", "predicted_excess_delay",
        ]

    def test_fastest_uses_predicted_travel_time(self, three_path_graph):
        graph, adj = three_path_graph
        fastest = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)[0]

        assert [(e["from_node"], e["to_node"]) for e in fastest.path] == [
            (0, 1), (1, 4),
        ]
        assert fastest.optimization_cost == pytest.approx(288.0)
        assert fastest.search_time_seconds == pytest.approx(288.0)
        assert fastest.reported_eta_minutes == pytest.approx(288.0 * C0 / 60.0)

    def test_shortest_uses_distance(self, three_path_graph):
        graph, adj = three_path_graph
        shortest = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)[1]

        assert [(e["from_node"], e["to_node"]) for e in shortest.path] == [
            (0, 2), (2, 4),
        ]
        assert shortest.optimization_cost == pytest.approx(1600.0)
        assert shortest.total_distance_km == pytest.approx(1.6)

    def test_least_congested_uses_excess_delay(self, three_path_graph):
        graph, adj = three_path_graph
        least = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)[2]

        assert [(e["from_node"], e["to_node"]) for e in least.path] == [
            (0, 3), (3, 4),
        ]
        # 360 s free-flow * (0 + 0.001) per edge
        assert least.optimization_cost == pytest.approx(0.72)
        assert least.total_distance_km == pytest.approx(6.0)

    def test_every_eta_uses_weight_seconds_not_objective_cost(self, three_path_graph):
        graph, adj = three_path_graph
        options = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)
        expected_seconds = {
            "fastest": 288.0,
            "shortest": 345.6,
            "least_congested": 720.0,
        }

        for option in options:
            seconds = expected_seconds[option.option_id]
            assert option.search_time_seconds == pytest.approx(seconds)
            assert option.reported_eta_minutes == pytest.approx(seconds * C0 / 60.0)

        shortest = options[1]
        assert shortest.reported_eta_minutes == pytest.approx(9.216)
        # Distance-based ETA would have been 1600 * 1.6 / 60 ~= 42.67 min.
        assert shortest.reported_eta_minutes != pytest.approx(1600 * C0 / 60.0)

        least = options[2]
        assert least.reported_eta_minutes == pytest.approx(19.2)

    def test_static_warning_present_on_every_option(self, three_path_graph):
        graph, adj = three_path_graph
        options = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)
        for option in options:
            assert WEIGHT_SNAPSHOT_WARNING in option.warnings

    def test_least_congested_formula_positive_excess(self):
        # 1000 m @ 50 km/h = 72 s free flow; ratio 2.0 -> excess ratio 1.0
        edge = _make_edge("e", 1, 0, 1, 1000.0, 50.0, 2.0)
        assert _least_congested_edge_cost(edge) == pytest.approx(72.0 * 1.001)

    def test_least_congested_formula_floor_below_free_flow(self):
        # ratio < 1 -> max(ratio - 1, 0) == 0, only the 0.001 floor remains
        edge = _make_edge("e", 1, 0, 1, 1000.0, 50.0, 0.8)
        assert _least_congested_edge_cost(edge) == pytest.approx(72.0 * 0.001)


# ── 4. Duplicate elimination ─────────────────────────────────────
class TestDeduplication:
    def test_single_path_returns_only_fastest(self):
        nodes = {0: NODES[0], 1: NODES[1], 2: NODES[2]}
        edges = [
            _make_edge("e01", 1, 0, 1, 1000.0, 50.0, 1.5),
            _make_edge("e12", 2, 1, 2, 1000.0, 50.0, 1.5),
        ]
        graph = _graph(edges, nodes)
        options = generate_route_options(0, 2, graph, _adjacency(edges))

        assert len(options) == 1
        assert options[0].option_id == "fastest"
        assert [e["segmentId"] for e in options[0].path] == [1, 2]


# ── 5. Failure propagation ───────────────────────────────────────
class TestRoutingFailures:
    def test_unreachable_destination_raises(self):
        edges = [_make_edge("e01", 1, 0, 1, 1000.0, 50.0, 1.0)]
        graph = _graph(edges)
        with pytest.raises(ValueError, match="UNREACHABLE"):
            generate_route_options(0, 4, graph, _adjacency(edges))

    @pytest.mark.parametrize(
        "bad_cost",
        [0.0, -1.0, float("nan"), float("inf")],
        ids=["zero", "negative", "nan", "inf"],
    )
    def test_invalid_edge_cost_raises(self, bad_cost):
        edges = _three_path_edges()
        graph = _graph(edges)
        with pytest.raises(ValueError, match="INVALID_EDGE_COST"):
            dijkstra(
                0, 4, _adjacency(edges), graph.scc_nodes,
                cost_fn=lambda _edge: bad_cost,
            )

    def test_default_dijkstra_cost_is_unchanged(self, three_path_graph):
        graph, adj = three_path_graph
        total, path = dijkstra(0, 4, adj, graph.scc_nodes)

        assert total == pytest.approx(288.0)
        assert [e.edge_key for e in path] == ["e01", "e14"]

    def test_cost_fn_accepted_as_final_positional_argument(self, three_path_graph):
        graph, adj = three_path_graph
        total, path = dijkstra(
            0, 4, adj, graph.scc_nodes, lambda edge: edge.distance_m,
        )

        assert total == pytest.approx(1600.0)
        assert [e.edge_key for e in path] == ["e02", "e24"]

    def test_default_cost_rejects_non_positive_weight(self):
        edge = _make_edge("e01", 1, 0, 1, 1000.0, 50.0, 2.0)
        edge.weight_seconds = 0.0
        graph = _graph([edge])

        with pytest.raises(ValueError, match="INVALID_EDGE_COST"):
            dijkstra(0, 1, _adjacency([edge]), graph.scc_nodes)


# ── 6. Route coordinate reconstruction ───────────────────────────
class TestRouteCoordinates:
    def test_ordered_origin_through_destination(self):
        edges = _three_path_edges()[:2]
        coords = build_route_coordinates(edges, NODES)

        assert coords == [
            [28.6000, 77.2000],
            [28.6000, 77.2010],
            [28.6000, 77.2020],
        ]

    def test_empty_path_returns_empty_list(self):
        assert build_route_coordinates([], NODES) == []

    def test_options_carry_coordinates(self, three_path_graph):
        graph, adj = three_path_graph
        options = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)

        for option in options:
            assert option.route_coordinates[0] == [28.6000, 77.2000]
            assert option.route_coordinates[-1] == [28.6000, 77.2020]
            assert len(option.route_coordinates) == 3


# ── 7. API compatibility ─────────────────────────────────────────
def _patch_api_environment(monkeypatch, graph, snapshot, tomtom=None):
    import backend.api as api_mod
    import backend.predict_snapshot as predict_mod

    monkeypatch.setattr(api_mod, "_graph", graph)
    monkeypatch.setattr(api_mod, "_stack", object())
    monkeypatch.setattr(api_mod, "_tomtom_client", tomtom)
    monkeypatch.setattr(api_mod, "_segment_midpoints", {})

    def fake_predict_snapshot(departure_datetime, mode, stack=None):
        return snapshot.copy(), {}

    monkeypatch.setattr(predict_mod, "predict_snapshot", fake_predict_snapshot)
    return api_mod


def _api_request(
    api_mod,
    dest_lat=28.6000,
    dest_lon=77.2020,
    origin_lat=28.6000,
    origin_lon=77.2000,
):
    return api_mod.RouteRequest(
        origin_lat=origin_lat,
        origin_lon=origin_lon,
        dest_lat=dest_lat,
        dest_lon=dest_lon,
        departure_datetime=DEPARTURE,
        mode=MODE,
    )


def _tomtom_stub(results=None, error=None):
    def fetch(segment_ids, midpoints, max_queries=80):
        if error is not None:
            raise error
        return {} if results is None else results

    return types.SimpleNamespace(available=True, get_flow_for_segments_concurrent=fetch)


def _flow_results_for(edges, segment_ids):
    ratios = {edge.segment_id: edge.clipped_ratio for edge in edges}
    return {
        segment_id: types.SimpleNamespace(
            ratio=ratios[segment_id], road_closure=False,
        )
        for segment_id in segment_ids
    }


def _api_data_with_tomtom(monkeypatch, edges, tomtom):
    graph = _graph(edges)
    api_mod = _patch_api_environment(monkeypatch, graph, _snapshot(edges), tomtom=tomtom)
    return api_mod, api_mod.post_route(_api_request(api_mod))


class TestApiResponse:
    def test_route_options_and_legacy_fields(self, monkeypatch):
        edges = _three_path_edges()
        graph = _graph(edges)
        api_mod = _patch_api_environment(monkeypatch, graph, _snapshot(edges))

        data = api_mod.post_route(_api_request(api_mod))

        assert data["status"] == "success"
        options = data["route_options"]
        assert [o["id"] for o in options] == [
            "fastest", "shortest", "least_congested",
        ]

        required_option_fields = {
            "id", "label", "objective", "distance_km", "eta_minutes",
            "search_time_seconds", "predicted_travel_time_seconds",
            "mean_ratio", "max_ratio", "edge_count",
            "synthetic_reverse_edges", "optimization_cost",
            "optimization_cost_unit", "warnings",
            "route", "route_coordinates",
        }
        for option in options:
            assert required_option_fields <= set(option.keys())
            assert option["warnings"]

        primary = options[0]
        assert data["distance_km"] == pytest.approx(primary["distance_km"])
        assert data["eta_minutes"] == pytest.approx(primary["eta_minutes"])
        assert data["search_time_seconds"] == pytest.approx(primary["search_time_seconds"])
        assert data["mean_ratio"] == pytest.approx(primary["mean_ratio"])
        assert data["max_ratio"] == pytest.approx(primary["max_ratio"])
        assert data["synthetic_reverse_edges"] == primary["synthetic_reverse_edges"]
        assert data["route"] == primary["route"]
        assert data["route_coordinates"] == primary["route_coordinates"]

        assert data["distance_km"] == pytest.approx(2.0)
        assert data["search_time_seconds"] == pytest.approx(288.0)
        assert data["eta_minutes"] == pytest.approx(7.68)
        assert data["route_coordinates"] == [
            [28.6000, 77.2000],
            [28.6000, 77.2010],
            [28.6000, 77.2020],
        ]

        legacy_fields = {
            "status", "origin", "destination", "distance_km", "eta_minutes",
            "search_time_seconds", "predicted_travel_time_seconds",
            "mean_ratio", "max_ratio",
            "synthetic_reverse_edges", "origin_snap_distance_m",
            "destination_snap_distance_m", "destinationSnapFallback",
            "warnings", "route",
            "timing_dijkstra_seconds", "timing_route_options_seconds",
            "timing_route_generation_seconds",
        }
        assert legacy_fields <= set(data.keys())
        assert data["warnings"]

        assert data["origin"]["node_id"] == 0
        assert data["destination"]["node_id"] == 4
        assert data["destinationSnapFallback"] is False

    def test_routing_value_error_maps_to_http_400(self, monkeypatch):
        edges = _three_path_edges()
        graph = _graph(edges)
        api_mod = _patch_api_environment(monkeypatch, graph, _snapshot(edges))

        with patch("backend.route.dijkstra", side_effect=ValueError("UNREACHABLE")):
            with pytest.raises(api_mod.HTTPException) as exc_info:
                api_mod.post_route(_api_request(api_mod))

        assert exc_info.value.status_code == 400
        assert "Routing error" in exc_info.value.detail
        assert "UNREACHABLE" in exc_info.value.detail

    def test_destination_fallback_extends_every_option(self, monkeypatch):
        edges = _three_path_edges()
        graph = _graph(edges)
        api_mod = _patch_api_environment(monkeypatch, graph, _snapshot(edges))

        # ~500 m east of node 4: beyond the 400 m radius, inside the 600 m
        # destination fallback radius.
        dest_lon = 77.2020 + 0.005116
        data = api_mod.post_route(_api_request(api_mod, dest_lon=dest_lon))

        assert data["destinationSnapFallback"] is True
        assert data["destination"]["node_id"] == 4

        for option in data["route_options"]:
            assert len(option["route_coordinates"]) == 4
            assert option["route_coordinates"][-1] == pytest.approx(
                [28.6000, dest_lon],
            )
        assert data["route_coordinates"][-1] == pytest.approx([28.6000, dest_lon])
        assert data["destination_connector_distance_m"] == pytest.approx(
            data["destination_snap_distance_m"]
        )
        assert data["origin_connector_distance_m"] == pytest.approx(0.0)
        assert data["graph_routed_distance_km"] == pytest.approx(data["distance_km"])
        assert data["total_displayed_distance_m"] == pytest.approx(
            data["graph_routed_distance_m"]
            + data["origin_connector_distance_m"]
            + data["destination_connector_distance_m"]
        )
        assert data["total_displayed_distance_km"] == pytest.approx(
            data["total_displayed_distance_m"] / 1000.0
        )
        assert data["distance_km_basis"] == "graph_routed_edges_only"
        assert data["total_displayed_distance_basis"] == (
            "graph_edge_distance_plus_straight_line_endpoint_connectors"
        )
        assert data["connector_travel_time_estimate_seconds"] is None
        assert data["eta_includes_connectors"] is False
        assert data["predicted_travel_time_seconds"] == pytest.approx(
            data["graph_travel_time_estimate_seconds"]
        )

        baseline = api_mod.post_route(_api_request(api_mod))
        for option, baseline_option in zip(data["route_options"], baseline["route_options"]):
            assert option["graph_routed_distance_km"] == pytest.approx(
                baseline_option["graph_routed_distance_km"]
            )
            assert option["eta_minutes"] == pytest.approx(baseline_option["eta_minutes"])
            assert option["optimization_cost"] == pytest.approx(
                baseline_option["optimization_cost"]
            )
            assert option["optimization_cost_includes_connectors"] is False
            assert option["destination_connector_distance_m"] == pytest.approx(
                data["destination_connector_distance_m"]
            )
            assert option["total_displayed_distance_m"] == pytest.approx(
                option["graph_routed_distance_m"]
                + option["origin_connector_distance_m"]
                + option["destination_connector_distance_m"]
            )
            assert option["connector_travel_time_estimate_seconds"] is None

    def test_normal_snap_and_zero_length_connectors(self, monkeypatch):
        edges = _three_path_edges()
        graph = _graph(edges)
        api_mod = _patch_api_environment(monkeypatch, graph, _snapshot(edges))

        data = api_mod.post_route(_api_request(api_mod))

        assert data["destinationSnapFallback"] is False
        assert data["originSnapFallback"] is False
        assert data["origin_connector_distance_m"] == pytest.approx(0.0)
        assert data["destination_connector_distance_m"] == pytest.approx(0.0)
        assert data["geometry_connectors"] == []
        assert data["total_displayed_distance_m"] == pytest.approx(
            data["graph_routed_distance_m"]
        )
        assert data["route_coordinates"] == [
            [28.6000, 77.2000],
            [28.6000, 77.2010],
            [28.6000, 77.2020],
        ]

    def test_origin_connector_is_explicit_and_included_in_total(self, monkeypatch):
        edges = _three_path_edges()
        graph = _graph(edges)
        api_mod = _patch_api_environment(monkeypatch, graph, _snapshot(edges))

        # 77.1997 is inside the normal snap radius and nearest to graph node 0.
        data = api_mod.post_route(_api_request(api_mod, origin_lon=77.1997))

        assert data["origin"]["actual_longitude"] == pytest.approx(77.1997)
        assert data["origin"]["longitude"] == pytest.approx(77.2000)
        assert data["origin_connector_distance_m"] == pytest.approx(
            data["origin_snap_distance_m"]
        )
        assert data["origin_connector_distance_m"] > 0
        assert data["destination_connector_distance_m"] == pytest.approx(0.0)
        assert data["geometry_connectors"][0]["endpoint"] == "origin"
        assert data["geometry_connectors"][0]["road_routed"] is False
        assert data["geometry_connectors"][0]["travel_time_estimate_seconds"] is None
        assert data["route_coordinates"][0] == pytest.approx([28.6000, 77.1997])
        assert data["route_coordinates"][1] == pytest.approx([28.6000, 77.2000])
        assert data["total_displayed_distance_m"] == pytest.approx(
            data["graph_routed_distance_m"] + data["origin_connector_distance_m"]
        )

    def test_unrelated_tomtom_result_does_not_label_routes_live(self, monkeypatch):
        edges = _three_path_edges() + [
            _make_edge("e40", 999, 4, 0, 1000.0, 50.0, 1.5),
        ]
        results = _flow_results_for(edges, {999})
        _api_mod, data = _api_data_with_tomtom(
            monkeypatch, edges, _tomtom_stub(results),
        )

        assert data["trafficSegmentsMatched"] == 1
        assert data["trafficSource"] == "historical_fallback"
        assert data["trafficDataAvailable"] is False
        assert data["trafficCoverageStatus"] == "none"
        assert data["trafficRouteSegmentsWithLiveOverrides"] == 0
        assert all(o["traffic_coverage_status"] == "none" for o in data["route_options"])
        assert all(o["traffic_source"] == "historical_fallback" for o in data["route_options"])

    def test_all_route_segments_can_have_full_live_coverage(self, monkeypatch):
        edges = _three_path_edges()
        results = _flow_results_for(edges, {edge.segment_id for edge in edges})
        _api_mod, data = _api_data_with_tomtom(
            monkeypatch, edges, _tomtom_stub(results),
        )

        assert len(data["route_options"]) == 3
        assert data["trafficSource"] == "tomtom_live"
        assert data["trafficCoverageStatus"] == "full"
        assert data["trafficCoveragePercent"] == pytest.approx(100.0)
        assert data["historicalPredictionFallbackUsed"] is False
        for option in data["route_options"]:
            assert option["traffic_coverage_status"] == "full"
            assert option["traffic_source"] == "tomtom_live"
            assert option["traffic_segments_total"] == 2
            assert option["traffic_segments_with_live_overrides"] == 2
            assert option["traffic_coverage_percent"] == pytest.approx(100.0)
            assert option["historical_prediction_fallback_used"] is False

    def test_alternatives_report_full_partial_and_no_coverage(self, monkeypatch):
        edges = _three_path_edges()
        results = _flow_results_for(edges, {101, 102, 201})
        _api_mod, data = _api_data_with_tomtom(
            monkeypatch, edges, _tomtom_stub(results),
        )

        options = {option["id"]: option for option in data["route_options"]}
        assert options["fastest"]["traffic_coverage_status"] == "full"
        assert options["fastest"]["traffic_source"] == "tomtom_live"
        assert options["fastest"]["traffic_coverage_percent"] == pytest.approx(100.0)

        assert options["shortest"]["traffic_coverage_status"] == "partial"
        assert options["shortest"]["traffic_source"] == "mixed"
        assert options["shortest"]["traffic_segments_total"] == 2
        assert options["shortest"]["traffic_segments_with_live_overrides"] == 1
        assert options["shortest"]["traffic_coverage_percent"] == pytest.approx(50.0)
        assert options["shortest"]["historical_prediction_fallback_used"] is True

        assert options["least_congested"]["traffic_coverage_status"] == "none"
        assert options["least_congested"]["traffic_source"] == "historical_fallback"
        assert options["least_congested"]["historical_prediction_fallback_used"] is True

    def test_partial_primary_route_is_classified_as_mixed(self, monkeypatch):
        edges = _three_path_edges()
        results = _flow_results_for(edges, {101})
        _api_mod, data = _api_data_with_tomtom(
            monkeypatch, edges, _tomtom_stub(results),
        )

        assert data["trafficSource"] == "mixed"
        assert data["trafficDataAvailable"] is True
        assert data["trafficCoverageStatus"] == "partial"
        assert data["trafficRouteSegmentsTotal"] == 2
        assert data["trafficRouteSegmentsWithLiveOverrides"] == 1
        assert data["trafficCoveragePercent"] == pytest.approx(50.0)
        assert data["historicalPredictionFallbackUsed"] is True
        assert any("Partial TomTom traffic" in warning for warning in data["warnings"])

    def test_no_live_results_uses_historical_fallback(self, monkeypatch):
        edges = _three_path_edges()
        _api_mod, data = _api_data_with_tomtom(
            monkeypatch, edges, _tomtom_stub({}),
        )

        assert data["trafficSource"] == "historical_fallback"
        assert data["trafficDataAvailable"] is False
        assert data["trafficCoverageStatus"] == "none"
        assert data["trafficSegmentsMatched"] == 0
        assert data["historicalPredictionFallbackUsed"] is True
        assert data["trafficQueryStatus"] == "unknown"
        assert data["trafficQueryComplete"] is None

    def test_incomplete_batch_metadata_is_exposed_with_historical_fallback(self, monkeypatch):
        from backend.tomtom import FlowBatchResult

        edges = _three_path_edges()
        failed_batch = FlowBatchResult(
            {},
            requested_count=2,
            failed_count=2,
            attempted=True,
        )
        _api_mod, data = _api_data_with_tomtom(
            monkeypatch, edges, _tomtom_stub(failed_batch),
        )

        assert data["trafficSource"] == "historical_fallback"
        assert data["trafficQueryStatus"] == "partial"
        assert data["trafficQueryComplete"] is False
        assert data["trafficQueryFailedSegments"] == 2
        assert data["trafficQueryRequestedSegments"] == 2
        assert data["trafficQuerySucceededSegments"] == 0

    def test_malformed_tomtom_results_are_not_applied(self, monkeypatch):
        edges = _three_path_edges()
        results = {
            101: types.SimpleNamespace(ratio=float("nan"), road_closure=False),
            102: types.SimpleNamespace(ratio=float("inf"), road_closure=False),
            201: types.SimpleNamespace(),
            202: "malformed flow result",
        }
        _api_mod, data = _api_data_with_tomtom(
            monkeypatch, edges, _tomtom_stub(results),
        )

        assert data["trafficSegmentsMatched"] == 0
        assert data["trafficSource"] == "historical_fallback"
        assert all(o["traffic_coverage_status"] == "none" for o in data["route_options"])
        expected_ratios = {edge.segment_id: edge.clipped_ratio for edge in edges}
        for option in data["route_options"]:
            for edge in option["route"]:
                assert edge["ratio"] == pytest.approx(
                    expected_ratios[edge["segmentId"]]
                )

    @pytest.mark.parametrize(
        "error", [TimeoutError("batch timeout"), RuntimeError("TomTom unavailable")],
        ids=["timeout", "failure"],
    )
    def test_tomtom_timeout_or_failure_falls_back(self, monkeypatch, error):
        edges = _three_path_edges()
        _api_mod, data = _api_data_with_tomtom(
            monkeypatch, edges, _tomtom_stub(error=error),
        )

        assert data["status"] == "success"
        assert data["trafficSource"] == "historical_fallback"
        assert data["trafficSegmentsMatched"] == 0
        assert data["trafficCoverageStatus"] == "none"
        assert data["historicalPredictionFallbackUsed"] is True

    def test_all_route_options_share_the_same_weighted_snapshot(self, monkeypatch):
        import backend.route as route_mod

        edges = _three_path_edges()
        results = _flow_results_for(edges, {edge.segment_id for edge in edges})
        api_mod = _patch_api_environment(
            monkeypatch, _graph(edges), _snapshot(edges), _tomtom_stub(results),
        )
        original_dijkstra = route_mod.dijkstra
        weighted_snapshots = []

        def track_dijkstra(start_node, dest_node, weighted_adj, scc_nodes, cost_fn=None):
            weighted_snapshots.append(weighted_adj)
            return original_dijkstra(
                start_node, dest_node, weighted_adj, scc_nodes, cost_fn=cost_fn,
            )

        monkeypatch.setattr(route_mod, "dijkstra", track_dijkstra)
        data = api_mod.post_route(_api_request(api_mod))

        assert len(weighted_snapshots) == 6
        candidate_route_snapshots = weighted_snapshots[:3]
        final_route_snapshots = weighted_snapshots[3:]
        assert all(
            snapshot is candidate_route_snapshots[0]
            for snapshot in candidate_route_snapshots
        )
        assert all(
            snapshot is final_route_snapshots[0]
            for snapshot in final_route_snapshots
        )
        assert candidate_route_snapshots[0] is not final_route_snapshots[0]
        assert all(option["traffic_coverage_status"] == "full" for option in data["route_options"])

    def test_synthetic_reverse_coverage_uses_parent_segment_id(self):
        import backend.api as api_mod

        option = types.SimpleNamespace(path=[{
            "segmentId": 999,
            "parent_segment_id": 101,
            "edge_type": "synthetic_reverse",
        }])
        coverage = api_mod._route_traffic_coverage(option, {101})

        assert coverage["traffic_segments_total"] == 1
        assert coverage["traffic_segments_with_live_overrides"] == 1
        assert coverage["traffic_coverage_status"] == "full"

    def test_api_dedupes_identical_objectives(self, monkeypatch):
        edges = [
            _make_edge("e01", 101, 0, 1, 1000.0, 50.0, 1.5),
            _make_edge("e14", 102, 1, 4, 1000.0, 50.0, 1.5),
        ]
        graph = _graph(edges)
        api_mod = _patch_api_environment(monkeypatch, graph, _snapshot(edges))

        data = api_mod.post_route(_api_request(api_mod))

        assert [o["id"] for o in data["route_options"]] == ["fastest"]
        assert data["distance_km"] == pytest.approx(2.0)
        assert data["route_options"][0]["distance_km"] == pytest.approx(2.0)


# ── 8. Optimization cost units ──────────────────────────────────
def _expected_least_congested_cost(path: list[dict]) -> float:
    total = 0.0
    for edge in path:
        free_flow_seconds = edge["distance_m"] / (edge["speedLimit_kmh"] / 3.6)
        total += free_flow_seconds * (max(edge["ratio"] - 1.0, 0.0) + 0.001)
    return total


def _api_data_for(monkeypatch, edges):
    graph = _graph(edges)
    api_mod = _patch_api_environment(monkeypatch, graph, _snapshot(edges))
    return api_mod.post_route(_api_request(api_mod))


class TestOptimizationCostUnits:
    def test_exact_unit_mapping(self, three_path_graph):
        graph, adj = three_path_graph
        options = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)

        assert [(o.option_id, o.optimization_cost_unit) for o in options] == [
            ("fastest", "seconds"),
            ("shortest", "meters"),
            ("least_congested", "excess_delay_seconds"),
        ]

    def test_unit_matches_cost_magnitude(self, three_path_graph):
        graph, adj = three_path_graph
        fastest, shortest, least = generate_route_options(
            0, 4, graph, adj, DEPARTURE, MODE,
        )

        assert fastest.optimization_cost_unit == "seconds"
        assert fastest.optimization_cost == pytest.approx(
            sum(e["weight_seconds"] for e in fastest.path)
        )
        assert shortest.optimization_cost_unit == "meters"
        assert shortest.optimization_cost == pytest.approx(
            sum(e["distance_m"] for e in shortest.path)
        )
        assert least.optimization_cost_unit == "excess_delay_seconds"
        assert least.optimization_cost == pytest.approx(
            _expected_least_congested_cost(least.path)
        )

    def test_api_exposes_all_three_units(self, monkeypatch):
        data = _api_data_for(monkeypatch, _three_path_edges())
        units = [o["optimization_cost_unit"] for o in data["route_options"]]

        assert units == ["seconds", "meters", "excess_delay_seconds"]
        assert all(isinstance(unit, str) and unit for unit in units)


# ── 9. Predicted travel time (ETA basis) ────────────────────────
class TestPredictedTravelTime:
    def test_matches_sum_of_weight_seconds(self, three_path_graph):
        graph, adj = three_path_graph
        options = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)

        for option in options:
            assert option.predicted_travel_time_seconds == pytest.approx(
                sum(e["weight_seconds"] for e in option.path)
            )

    def test_expected_values(self, three_path_graph):
        graph, adj = three_path_graph
        options = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)

        assert [o.predicted_travel_time_seconds for o in options] == pytest.approx(
            [288.0, 345.6, 720.0]
        )

    def test_drives_reported_eta(self, three_path_graph):
        graph, adj = three_path_graph
        options = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)

        for option in options:
            assert option.reported_eta_minutes == pytest.approx(
                option.predicted_travel_time_seconds * C0 / 60.0
            )

    def test_legacy_search_time_matches(self, three_path_graph):
        graph, adj = three_path_graph
        options = generate_route_options(0, 4, graph, adj, DEPARTURE, MODE)

        for option in options:
            assert option.search_time_seconds == pytest.approx(
                option.predicted_travel_time_seconds
            )
        assert [o.search_time_seconds for o in options] == pytest.approx(
            [288.0, 345.6, 720.0]
        )

    def test_top_level_mirrors_primary(self, monkeypatch):
        data = _api_data_for(monkeypatch, _three_path_edges())
        primary = data["route_options"][0]

        assert data["predicted_travel_time_seconds"] == pytest.approx(
            primary["predicted_travel_time_seconds"]
        )
        assert data["predicted_travel_time_seconds"] == pytest.approx(288.0)
        assert data["eta_minutes"] == pytest.approx(
            data["predicted_travel_time_seconds"] * C0 / 60.0
        )
        assert data["eta_minutes"] == pytest.approx(7.68)


# ── 10. Alternative counts ──────────────────────────────────────
class TestAlternativeCounts:
    def test_single_option_graph(self, monkeypatch):
        edges = [
            _make_edge("e01", 101, 0, 1, 1000.0, 50.0, 1.5),
            _make_edge("e14", 102, 1, 4, 1000.0, 50.0, 1.5),
        ]
        data = _api_data_for(monkeypatch, edges)

        assert len(data["route_options"]) == 1
        option = data["route_options"][0]
        assert option["predicted_travel_time_seconds"] > 0
        assert option["optimization_cost_unit"] == "seconds"
        assert data["predicted_travel_time_seconds"] == pytest.approx(
            option["predicted_travel_time_seconds"]
        )

    def test_two_option_graph(self, monkeypatch):
        edges = [
            e for e in _three_path_edges()
            if e.edge_key not in {"e02", "e24"}
        ]
        data = _api_data_for(monkeypatch, edges)

        assert [o["id"] for o in data["route_options"]] == [
            "fastest", "least_congested",
        ]
        for option in data["route_options"]:
            assert option["predicted_travel_time_seconds"] > 0
        assert [o["optimization_cost_unit"] for o in data["route_options"]] == [
            "seconds", "excess_delay_seconds",
        ]
        assert data["predicted_travel_time_seconds"] == pytest.approx(
            data["route_options"][0]["predicted_travel_time_seconds"]
        )

    def test_three_option_graph(self, monkeypatch):
        data = _api_data_for(monkeypatch, _three_path_edges())

        assert len(data["route_options"]) == 3
        for option in data["route_options"]:
            assert option["predicted_travel_time_seconds"] > 0
            assert option["optimization_cost_unit"]
        assert data["predicted_travel_time_seconds"] == pytest.approx(
            data["route_options"][0]["predicted_travel_time_seconds"]
        )


# ── 11. Timing fields ───────────────────────────────────────────
class TestTimingFields:
    def test_legacy_timing_keys_agree(self, monkeypatch):
        data = _api_data_for(monkeypatch, _three_path_edges())

        dijkstra_seconds = data["timing_dijkstra_seconds"]
        route_options_seconds = data["timing_route_options_seconds"]
        generation_seconds = data["timing_route_generation_seconds"]

        assert dijkstra_seconds >= 0
        assert route_options_seconds >= 0
        assert generation_seconds >= 0
        assert route_options_seconds == dijkstra_seconds
        assert generation_seconds == dijkstra_seconds

    def test_timed_block_spans_all_objectives(self, monkeypatch):
        edges = _three_path_edges()
        graph = _graph(edges)
        api_mod = _patch_api_environment(monkeypatch, graph, _snapshot(edges))

        with patch("backend.route.dijkstra", side_effect=dijkstra) as spy:
            data = api_mod.post_route(_api_request(api_mod))

        assert spy.call_count == 3
        assert len(data["route_options"]) == 3
        # Milliseconds versus a 288 s route: the timed block cannot be the
        # search time itself.
        assert data["timing_route_generation_seconds"] < data["search_time_seconds"]
