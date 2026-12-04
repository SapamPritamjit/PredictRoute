from __future__ import annotations

import json
import pickle
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest

import backend.road_geometry as road_geometry_module
from backend.road_geometry import (
    GEOMETRY_FORMAT_VERSION,
    GeometryArtifactError,
    GeometryBuildError,
    MissingRoadGeometryError,
    RoadGeometryStore,
    build_geometry_sidecar,
    coordinate_distance_m,
)
from backend.route import (
    GraphArtifacts,
    WeightedEdge,
    attach_endpoint_connectors,
    build_route_coordinates,
    generate_route_options,
)


# Exact LineString coordinates and edge IDs from the audited Delhi GeoJSON and
# graph. The second feature shares the first feature's graph junction at node 9.
_REAL_FIRST_ID = -13560345652964
_REAL_SECOND_ID = 13560345214848
_REAL_FEATURES = [
    {
        "type": "Feature",
        "properties": {"segmentId": _REAL_FIRST_ID},
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [77.27067, 28.64349],
                [77.27067, 28.6435],
                [77.27065, 28.64353],
            ],
        },
    },
    {
        "type": "Feature",
        "properties": {"segmentId": _REAL_SECOND_ID},
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [77.27065, 28.64353],
                [77.27064, 28.64355],
                [77.27063, 28.64357],
                [77.27061, 28.64358],
            ],
        },
    },
]
_REAL_NODES = {
    8: (77.27067, 28.64349),
    9: (77.27065, 28.64353),
    18684: (77.27061, 28.64358),
}


def _write_graph(tmp_path: Path, nodes, edges) -> Path:
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir(parents=True)
    with (graph_dir / "nodes.pkl").open("wb") as nodes_file:
        pickle.dump(nodes, nodes_file)
    pd.DataFrame(edges).to_csv(graph_dir / "edges.csv", index=False)
    return graph_dir


def _real_graph(tmp_path: Path) -> Path:
    return _write_graph(
        tmp_path,
        _REAL_NODES,
        [
            {
                "edge_key": f"obs_{_REAL_FIRST_ID}",
                "segment_id": _REAL_FIRST_ID,
                "parent_segment_id": None,
                "from_node": 8,
                "to_node": 9,
                "edge_type": "observed",
            },
            {
                "edge_key": f"obs_{_REAL_SECOND_ID}",
                "segment_id": _REAL_SECOND_ID,
                "parent_segment_id": None,
                "from_node": 9,
                "to_node": 18684,
                "edge_type": "observed",
            },
            {
                "edge_key": f"syn_{_REAL_FIRST_ID}",
                "segment_id": _REAL_FIRST_ID,
                "parent_segment_id": _REAL_FIRST_ID,
                "from_node": 9,
                "to_node": 8,
                "edge_type": "synthetic_reverse",
            },
        ],
    )


def _write_geojson(path: Path, features) -> Path:
    path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}),
        encoding="utf-8",
    )
    return path


def _weighted_edge(
    edge_key: str,
    segment_id: int,
    from_node: int,
    to_node: int,
    *,
    edge_type: str = "observed",
    parent_segment_id: int | None = None,
    distance_m: float = 100.0,
    speed_kmh: float = 50.0,
    ratio: float = 1.5,
) -> WeightedEdge:
    if parent_segment_id is None:
        parent_segment_id = segment_id
    return WeightedEdge(
        edge_key=edge_key,
        segment_id=segment_id,
        parent_segment_id=parent_segment_id,
        from_node=from_node,
        to_node=to_node,
        distance_m=distance_m,
        speedLimit_kmh=speed_kmh,
        frc=3,
        streetName="Road",
        edge_type=edge_type,
        clipped_ratio=ratio,
        weight_seconds=distance_m / (speed_kmh / 3.6) * ratio,
    )


def _write_store_schema(
    path: Path,
    *,
    geometry_ddl: str | None,
    format_version: str = GEOMETRY_FORMAT_VERSION,
) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute(
            "INSERT INTO metadata (key, value) VALUES ('format_version', ?)",
            (format_version,),
        )
        if geometry_ddl is not None:
            connection.execute(geometry_ddl)
        connection.commit()
    finally:
        connection.close()


def _make_store(path: Path, geometries: dict[int, list[list[float]]]) -> RoadGeometryStore:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute(
            "CREATE TABLE geometries ("
            "segment_id INTEGER PRIMARY KEY, coordinates_json TEXT NOT NULL, "
            "source_reversed_to_observed INTEGER NOT NULL, "
            "from_alignment_m REAL, to_alignment_m REAL)"
        )
        connection.execute(
            "INSERT INTO metadata (key, value) VALUES ('format_version', ?)",
            (GEOMETRY_FORMAT_VERSION,),
        )
        connection.executemany(
            "INSERT INTO geometries VALUES (?, ?, 0, NULL, NULL)",
            [
                (segment_id, json.dumps(coords, separators=(",", ":")))
                for segment_id, coords in geometries.items()
            ],
        )
    return RoadGeometryStore(path)


def _three_path_fixture(tmp_path: Path):
    nodes = {
        0: (77.2000, 28.6000),
        1: (77.2010, 28.6000),
        2: (77.2000, 28.6010),
        3: (77.1990, 28.6000),
        4: (77.2020, 28.6000),
    }
    edge_data = [
        ("e01", 101, 0, 1, 1000.0, 50.0, 2.0),
        ("e14", 102, 1, 4, 1000.0, 50.0, 2.0),
        ("e02", 201, 0, 2, 800.0, 50.0, 3.0),
        ("e24", 202, 2, 4, 800.0, 50.0, 3.0),
        ("e03", 301, 0, 3, 3000.0, 30.0, 1.0),
        ("e34", 302, 3, 4, 3000.0, 30.0, 1.0),
    ]
    edges = [
        _weighted_edge(key, segment_id, u, v, distance_m=distance, speed_kmh=speed, ratio=ratio)
        for key, segment_id, u, v, distance, speed, ratio in edge_data
    ]
    adjacency = {}
    for edge in edges:
        adjacency.setdefault(edge.from_node, []).append(edge)
    graph = GraphArtifacts(
        nodes=nodes,
        edges_df=pd.DataFrame(),
        adjacency={},
        scc_nodes=set(nodes),
        metadata={},
    )
    shapes = {}
    for edge in edges:
        start, end = nodes[edge.from_node], nodes[edge.to_node]
        midpoint = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2 + 0.0002)
        shapes[edge.segment_id] = [list(start), list(midpoint), list(end)]
    store = _make_store(tmp_path / "multi-route.sqlite", shapes)
    return graph, adjacency, store


def test_real_observed_geometry_extraction_and_lookup(tmp_path):
    graph_dir = _real_graph(tmp_path)
    source = _write_geojson(
        tmp_path / "source.geojson",
        [{"type": "Feature", "properties": {}, "geometry": None}, *_REAL_FEATURES],
    )
    sidecar = tmp_path / "route_geometries.sqlite"

    report = build_geometry_sidecar(source, graph_dir, sidecar)
    store = RoadGeometryStore(sidecar)
    geometry = store.get(_REAL_FIRST_ID)

    assert report["source_linestring_feature_count"] == 2
    assert report["geometries_extracted"] == 2
    assert report["observed_edges_supported"] == 2
    assert report["synthetic_reverse_edges_supported"] == 1
    assert report["synthetic_reverse_geometry_reversed_count"] == 1
    assert report["observed_endpoint_alignment_m"]["max"] == 0
    assert report["synthetic_endpoint_alignment_m"]["max"] == 0
    assert geometry is not None
    assert geometry.coordinates == tuple(
        (point[0], point[1]) for point in _REAL_FEATURES[0]["geometry"]["coordinates"]
    )
    store.close()


def test_synthetic_reverse_uses_endpoint_checked_reversed_parent_geometry(tmp_path):
    graph_dir = _real_graph(tmp_path)
    source = _write_geojson(tmp_path / "source.geojson", _REAL_FEATURES)
    sidecar = tmp_path / "reverse.sqlite"
    build_geometry_sidecar(source, graph_dir, sidecar)
    store = RoadGeometryStore(sidecar)
    reverse = _weighted_edge(
        "syn", _REAL_FIRST_ID, 9, 8,
        edge_type="synthetic_reverse", parent_segment_id=_REAL_FIRST_ID,
    )

    coordinates = build_route_coordinates([reverse], _REAL_NODES, store)

    assert coordinates == [
        [28.64353, 77.27065],
        [28.6435, 77.27067],
        [28.64349, 77.27067],
    ]
    store.close()


def test_consecutive_real_shapes_keep_lat_lon_order_and_drop_shared_junction(tmp_path):
    graph_dir = _real_graph(tmp_path)
    source = _write_geojson(tmp_path / "source.geojson", _REAL_FEATURES)
    sidecar = tmp_path / "joined.sqlite"
    build_geometry_sidecar(source, graph_dir, sidecar)
    store = RoadGeometryStore(sidecar)
    edges = [
        _weighted_edge("first", _REAL_FIRST_ID, 8, 9),
        _weighted_edge("second", _REAL_SECOND_ID, 9, 18684),
    ]

    coordinates = build_route_coordinates(edges, _REAL_NODES, store)

    assert coordinates == [
        [28.64349, 77.27067],
        [28.6435, 77.27067],
        [28.64353, 77.27065],
        [28.64355, 77.27064],
        [28.64357, 77.27063],
        [28.64358, 77.27061],
    ]
    assert len(coordinates) == 6
    store.close()


def test_reversed_observed_geometry_is_oriented_to_graph_direction(tmp_path):
    nodes = {0: (77.0, 28.0), 1: (77.001, 28.0)}
    graph_dir = _write_graph(
        tmp_path,
        nodes,
        [{
            "segment_id": 51,
            "parent_segment_id": None,
            "from_node": 0,
            "to_node": 1,
            "edge_type": "observed",
        }],
    )
    source = _write_geojson(tmp_path / "reversed-observed.geojson", [{
        "type": "Feature",
        "properties": {"segmentId": 51},
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [77.001, 28.0],
                [77.0005, 28.0001],
                [77.0, 28.0],
            ],
        },
    }])
    sidecar = tmp_path / "reversed-observed.sqlite"
    build_geometry_sidecar(source, graph_dir, sidecar)
    store = RoadGeometryStore(sidecar)

    geometry = store.get(51)
    coordinates = build_route_coordinates(
        [_weighted_edge("observed", 51, 0, 1)], nodes, store
    )

    assert geometry is not None and geometry.source_reversed_to_observed is True
    assert coordinates == [
        [28.0, 77.0],
        [28.0001, 77.0005],
        [28.0, 77.001],
    ]
    store.close()


def test_within_tolerance_junction_endpoints_are_normalized_only_at_endpoints(tmp_path):
    nodes = {
        0: (77.0, 28.0),
        1: (77.001, 28.0),
        2: (77.002, 28.0),
    }
    graph_dir = _write_graph(
        tmp_path,
        nodes,
        [
            {
                "segment_id": 61,
                "parent_segment_id": None,
                "from_node": 0,
                "to_node": 1,
                "edge_type": "observed",
            },
            {
                "segment_id": 62,
                "parent_segment_id": None,
                "from_node": 1,
                "to_node": 2,
                "edge_type": "observed",
            },
        ],
    )
    source = _write_geojson(tmp_path / "offset-junction.geojson", [
        {
            "type": "Feature",
            "properties": {"segmentId": 61},
            "geometry": {
                "type": "LineString",
                "coordinates": [
                    [77.0, 28.0],
                    [77.0005, 28.0001],
                    [77.00104, 28.0],
                ],
            },
        },
        {
            "type": "Feature",
            "properties": {"segmentId": 62},
            "geometry": {
                "type": "LineString",
                "coordinates": [
                    [77.00096, 28.0],
                    [77.0015, 28.0001],
                    [77.002, 28.0],
                ],
            },
        },
    ])
    sidecar = tmp_path / "offset-junction.sqlite"
    report = build_geometry_sidecar(source, graph_dir, sidecar)
    store = RoadGeometryStore(sidecar)
    first = store.get(61)
    second = store.get(62)
    assert first is not None and second is not None
    assert 0 < coordinate_distance_m(first.coordinates[-1], nodes[1]) < 25
    assert 0 < coordinate_distance_m(second.coordinates[0], nodes[1]) < 25
    assert coordinate_distance_m(first.coordinates[-1], second.coordinates[0]) > 0.05
    assert report["observed_edges_supported"] == 2

    coordinates = build_route_coordinates(
        [
            _weighted_edge("first", 61, 0, 1),
            _weighted_edge("second", 62, 1, 2),
        ],
        nodes,
        store,
    )

    assert coordinates == [
        [28.0, 77.0],
        [28.0001, 77.0005],
        [28.0, 77.001],
        [28.0001, 77.0015],
        [28.0, 77.002],
    ]
    assert coordinates.count([28.0, 77.001]) == 1
    store.close()


def test_missing_geometry_is_explicit(tmp_path):
    store = _make_store(tmp_path / "empty.sqlite", {})
    edge = _weighted_edge("missing", 999, 8, 9)

    with pytest.raises(MissingRoadGeometryError, match="No original road geometry"):
        build_route_coordinates([edge], _REAL_NODES, store)
    store.close()


def test_missing_sqlite_database_is_reported_without_creating_it(tmp_path):
    path = tmp_path / "missing.sqlite"
    store = RoadGeometryStore(path)

    with pytest.raises(GeometryArtifactError, match="sidecar is missing"):
        store.get(1)

    assert not path.exists()
    assert store._connection is None


def test_corrupt_sqlite_database_is_reported_and_not_retained(tmp_path):
    path = tmp_path / "corrupt.sqlite"
    path.write_bytes(b"not a SQLite database")
    store = RoadGeometryStore(path)

    with pytest.raises(GeometryArtifactError, match="Cannot open road geometry sidecar"):
        store.get(1)

    assert store._connection is None


@pytest.mark.parametrize(
    "geometry_ddl",
    [
        None,
        "CREATE TABLE geometries ("
        "segment_id INTEGER PRIMARY KEY, "
        "source_reversed_to_observed INTEGER NOT NULL)",
        "CREATE TABLE geometries ("
        "segment_id INTEGER PRIMARY KEY, "
        "coordinates_json TEXT NOT NULL, "
        "source_reversed_to_observed TEXT NOT NULL)",
    ],
    ids=["missing-table", "missing-column", "invalid-column-type"],
)
def test_incomplete_or_invalid_sqlite_schema_is_rejected(tmp_path, geometry_ddl):
    path = tmp_path / "invalid-schema.sqlite"
    _write_store_schema(path, geometry_ddl=geometry_ddl)
    store = RoadGeometryStore(path)

    with pytest.raises(GeometryArtifactError, match="schema"):
        store.get(1)

    assert store._connection is None


@pytest.mark.parametrize(
    ("geometry_ddl", "format_version", "expected_error"),
    [
        (None, GEOMETRY_FORMAT_VERSION, "schema"),
        (
            "CREATE TABLE geometries ("
            "segment_id INTEGER PRIMARY KEY, coordinates_json TEXT NOT NULL, "
            "source_reversed_to_observed INTEGER NOT NULL)",
            "unsupported",
            "Unsupported road geometry sidecar format",
        ),
    ],
    ids=["schema-initialization", "metadata-validation"],
)
def test_failed_sqlite_initialization_closes_connection(
    tmp_path, monkeypatch, geometry_ddl, format_version, expected_error
):
    path = tmp_path / "initialization-failure.sqlite"
    _write_store_schema(
        path, geometry_ddl=geometry_ddl, format_version=format_version
    )
    opened_connections = []
    original_connect = road_geometry_module.sqlite3.connect

    def tracking_connect(*args, **kwargs):
        connection = original_connect(*args, **kwargs)
        opened_connections.append(connection)
        return connection

    monkeypatch.setattr(road_geometry_module.sqlite3, "connect", tracking_connect)
    store = RoadGeometryStore(path)

    with pytest.raises(GeometryArtifactError, match=expected_error):
        store.get(1)

    assert store._connection is None
    assert len(opened_connections) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened_connections[0].execute("SELECT 1")


def test_concurrent_lookups_reuse_one_bounded_readonly_connection(tmp_path, monkeypatch):
    path = tmp_path / "concurrent.sqlite"
    geometries = {
        segment_id: [
            [77.0 + segment_id * 0.001, 28.0],
            [77.0005 + segment_id * 0.001, 28.0001],
        ]
        for segment_id in range(8)
    }
    writer_store = _make_store(path, geometries)
    writer_store.close()
    store = RoadGeometryStore(path, cache_size=3)
    opened_connections = []
    original_connect = road_geometry_module.sqlite3.connect

    def tracking_connect(*args, **kwargs):
        connection = original_connect(*args, **kwargs)
        opened_connections.append(connection)
        return connection

    monkeypatch.setattr(road_geometry_module.sqlite3, "connect", tracking_connect)
    requested_ids = [segment_id for _ in range(8) for segment_id in range(8)]

    with ThreadPoolExecutor(max_workers=8) as executor:
        geometries_found = list(executor.map(store.get, requested_ids))

    found_ids = [
        geometry.segment_id for geometry in geometries_found
        if geometry is not None
    ]
    assert found_ids == requested_ids
    assert len(opened_connections) == 1
    connection = store._connection
    assert connection is not None and connection is opened_connections[0]
    assert len(store._cache) <= store._cache_size == 3
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        connection.execute("CREATE TABLE forbidden (id INTEGER)")
    store.close()


def test_invalid_coordinates_are_rejected_during_extraction(tmp_path):
    graph_dir = _write_graph(
        tmp_path,
        {0: (77.0, 28.0), 1: (77.001, 28.0)},
        [{"segment_id": 1, "parent_segment_id": None, "from_node": 0,
          "to_node": 1, "edge_type": "observed"}],
    )
    invalid = {
        "type": "Feature",
        "properties": {"segmentId": 1},
        "geometry": {"type": "LineString", "coordinates": [[77.0, 28.0], [181.0, 28.0]]},
    }

    with pytest.raises(GeometryBuildError) as exc_info:
        build_geometry_sidecar(
            _write_geojson(tmp_path / "invalid.geojson", [invalid]),
            graph_dir,
            tmp_path / "invalid.sqlite",
        )

    assert exc_info.value.report["invalid_geometry_count"] == 1
    assert not (tmp_path / "invalid.sqlite").exists()


def test_endpoint_misalignment_is_rejected(tmp_path):
    graph_dir = _write_graph(
        tmp_path,
        {0: (77.0, 28.0), 1: (77.001, 28.0)},
        [{"segment_id": 1, "parent_segment_id": None, "from_node": 0,
          "to_node": 1, "edge_type": "observed"}],
    )
    feature = {
        "type": "Feature",
        "properties": {"segmentId": 1},
        "geometry": {"type": "LineString", "coordinates": [[77.1, 28.0], [77.101, 28.0]]},
    }

    with pytest.raises(GeometryBuildError) as exc_info:
        build_geometry_sidecar(
            _write_geojson(tmp_path / "misaligned.geojson", [feature]),
            graph_dir,
            tmp_path / "misaligned.sqlite",
        )

    assert exc_info.value.report["endpoint_alignment_issue_count"] == 1
    assert exc_info.value.report["missing_observed_segment_count"] == 1


def test_duplicate_segment_ids_are_rejected(tmp_path):
    graph_dir = _write_graph(
        tmp_path,
        {0: (77.0, 28.0), 1: (77.001, 28.0)},
        [{"segment_id": 1, "parent_segment_id": None, "from_node": 0,
          "to_node": 1, "edge_type": "observed"}],
    )
    feature = {
        "type": "Feature",
        "properties": {"segmentId": 1},
        "geometry": {"type": "LineString", "coordinates": [[77.0, 28.0], [77.001, 28.0]]},
    }

    with pytest.raises(GeometryBuildError) as exc_info:
        build_geometry_sidecar(
            _write_geojson(tmp_path / "duplicate.geojson", [feature, feature]),
            graph_dir,
            tmp_path / "duplicate.sqlite",
        )

    assert exc_info.value.report["duplicate_segment_id_count"] == 1


def test_snap_connectors_remain_separate_from_road_geometry(tmp_path):
    graph_dir = _real_graph(tmp_path)
    source = _write_geojson(tmp_path / "source.geojson", _REAL_FEATURES)
    sidecar = tmp_path / "connectors.sqlite"
    build_geometry_sidecar(source, graph_dir, sidecar)
    store = RoadGeometryStore(sidecar)
    edge = _weighted_edge("first", _REAL_FIRST_ID, 8, 9)
    from backend.route import compute_route_metrics

    result = compute_route_metrics([edge], edge.weight_seconds, 8, 9)
    result.route_coordinates = build_route_coordinates([edge], _REAL_NODES, store)
    attach_endpoint_connectors(
        [result],
        origin_actual=(28.64348, 77.27066),
        origin_snapped=(28.64349, 77.27067),
        origin_distance_m=1.0,
        destination_actual=(28.64354, 77.27064),
        destination_snapped=(28.64353, 77.27065),
        destination_distance_m=1.0,
    )

    assert result.route_coordinates[0] == [28.64348, 77.27066]
    assert result.route_coordinates[1:-1] == [
        [28.64349, 77.27067],
        [28.6435, 77.27067],
        [28.64353, 77.27065],
    ]
    assert result.route_coordinates[-1] == [28.64354, 77.27064]
    assert [item["endpoint"] for item in result.geometry_connectors] == ["origin", "destination"]
    assert all(item["road_routed"] is False for item in result.geometry_connectors)
    assert all(item["travel_time_estimate_seconds"] is None for item in result.geometry_connectors)
    assert result.total_displayed_distance_m == pytest.approx(
        result.total_distance_m + 2.0
    )
    store.close()


def test_three_route_alternatives_change_geometry_not_routing_metrics(tmp_path):
    graph, adjacency, store = _three_path_fixture(tmp_path)
    before = generate_route_options(0, 4, graph, adjacency)
    after = generate_route_options(0, 4, graph, adjacency, geometry_store=store)

    assert [option.option_id for option in after] == [
        "fastest", "shortest", "least_congested",
    ]
    assert len(after) == 3
    for old, new in zip(before, after):
        assert [edge["segmentId"] for edge in new.path] == [
            edge["segmentId"] for edge in old.path
        ]
        for field in (
            "total_distance_m",
            "total_distance_km",
            "search_time_seconds",
            "predicted_travel_time_seconds",
            "reported_eta_seconds",
            "reported_eta_minutes",
            "weighted_mean_ratio",
            "max_ratio",
            "optimization_cost",
        ):
            assert getattr(new, field) == pytest.approx(getattr(old, field))
        assert len(new.route_coordinates) > len(old.route_coordinates)
        assert new.route_coordinates[0] == [28.6, 77.2]
        assert new.route_coordinates[-1] == [28.6, 77.202]
    store.close()


def test_api_response_before_after_geometry_keeps_route_contract(tmp_path, monkeypatch):
    import backend.api as api_mod
    import backend.predict_snapshot as predict_mod

    graph, adjacency, store = _three_path_fixture(tmp_path)
    edges = [edge for outgoing in adjacency.values() for edge in outgoing]
    graph.edges_df = pd.DataFrame([
        {
            "edge_key": edge.edge_key,
            "segment_id": edge.segment_id,
            "parent_segment_id": edge.parent_segment_id,
            "from_node": edge.from_node,
            "to_node": edge.to_node,
            "distance": edge.distance_m,
            "speedLimit": edge.speedLimit_kmh,
            "frc": edge.frc,
            "streetName": edge.streetName,
            "edge_type": edge.edge_type,
        }
        for edge in edges
    ])
    snapshot = pd.DataFrame({
        "segmentId": [edge.segment_id for edge in edges],
        "clipped_ratio": [edge.clipped_ratio for edge in edges],
    })
    monkeypatch.setattr(api_mod, "_graph", graph)
    monkeypatch.setattr(api_mod, "_stack", object())
    monkeypatch.setattr(api_mod, "_tomtom_client", None)
    monkeypatch.setattr(api_mod, "_road_geometry_store", None)
    monkeypatch.setattr(api_mod, "_segment_midpoints", {})
    monkeypatch.setattr(
        predict_mod,
        "predict_snapshot",
        lambda departure_datetime, mode, stack=None: (snapshot.copy(), {}),
    )
    request = api_mod.RouteRequest(
        origin_lat=28.6,
        origin_lon=77.2,
        dest_lat=28.6,
        dest_lon=77.202,
        departure_datetime="2024-08-27 08:00",
        mode="replay",
    )

    before = api_mod.post_route(request)
    monkeypatch.setattr(api_mod, "_road_geometry_store", store)
    after = api_mod.post_route(request)

    assert before["route"] == after["route"]
    assert len(before["route_coordinates"]) == 3
    assert len(after["route_coordinates"]) > len(before["route_coordinates"])
    assert len(before["route_options"]) == len(after["route_options"]) == 3
    for old, new in zip(before["route_options"], after["route_options"]):
        assert [edge["segmentId"] for edge in old["route"]] == [
            edge["segmentId"] for edge in new["route"]
        ]
        for field in (
            "distance_km",
            "search_time_seconds",
            "predicted_travel_time_seconds",
            "eta_minutes",
            "mean_ratio",
            "max_ratio",
            "optimization_cost",
        ):
            assert new[field] == pytest.approx(old[field])
        assert all(
            len(coordinate) == 2 for coordinate in new["route_coordinates"]
        )
    assert after["route_coordinates"] == after["route_options"][0]["route_coordinates"]
    store.close()
