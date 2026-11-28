"""Tests for multiple route comparison (PLAN-20261128-01).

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


def _api_request(api_mod, dest_lat=28.6000, dest_lon=77.2020):
    return api_mod.RouteRequest(
        origin_lat=28.6000,
        origin_lon=77.2000,
        dest_lat=dest_lat,
        dest_lon=dest_lon,
        departure_datetime=DEPARTURE,
        mode=MODE,
    )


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
            "search_time_seconds", "mean_ratio", "max_ratio", "edge_count",
            "synthetic_reverse_edges", "optimization_cost", "warnings",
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
        assert data["eta_minutes"] == pytest.approx(7.68)
        assert data["route_coordinates"] == [
            [28.6000, 77.2000],
            [28.6000, 77.2010],
            [28.6000, 77.2020],
        ]

        legacy_fields = {
            "status", "origin", "destination", "distance_km", "eta_minutes",
            "search_time_seconds", "mean_ratio", "max_ratio",
            "synthetic_reverse_edges", "origin_snap_distance_m",
            "destination_snap_distance_m", "destinationSnapFallback",
            "warnings", "route",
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

    def test_live_traffic_warning_applied_to_every_option(self, monkeypatch):
        edges = _three_path_edges()
        graph = _graph(edges)
        flow = types.SimpleNamespace(ratio=2.0, road_closure=False)
        tomtom = types.SimpleNamespace(
            available=True,
            get_flow_for_segments_concurrent=(
                lambda segment_ids, midpoints, max_queries=80: {101: flow}
            ),
        )
        api_mod = _patch_api_environment(
            monkeypatch, graph, _snapshot(edges), tomtom=tomtom,
        )

        data = api_mod.post_route(_api_request(api_mod))

        assert data["trafficSource"] == "tomtom_live"
        assert len(data["route_options"]) == 3
        for option in data["route_options"]:
            live = [w for w in option["warnings"] if "Live TomTom traffic" in w]
            assert len(live) == 1
        assert any("Live TomTom traffic" in w for w in data["warnings"])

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
