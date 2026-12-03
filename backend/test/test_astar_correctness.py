"""Focused correctness tests for the production A* implementation."""
from __future__ import annotations

import math
import random
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.route import (
    WeightedEdge,
    WeightedAdjacencySnapshot,
    _ASTAR_ALPHA_CACHE,
    _ASTAR_ALPHA_CACHE_CAPACITY,
    _ASTAR_ALPHA_CACHE_LOCK,
    _AStarDiagnostics,
    _ImmutableNodeCoordinates,
    _ImmutableSCC,
    _astar_with_diagnostics,
    _build_astar_heuristic,
    _clear_astar_alpha_cache,
    _haversine_m,
    _reconstruct_astar_path,
    _run_astar_search,
    astar,
    dijkstra,
)

EARTH_RADIUS_M = 6_371_000.0
V_MAX_MPS = 50.0 / 3.6
COST_TOL = 1e-9


def edge(
    source: int,
    target: int,
    cost: float,
    *,
    key: str | None = None,
    distance_m: float = 1.0,
    edge_type: str = "observed",
) -> WeightedEdge:
    return WeightedEdge(
        edge_key=key or f"{source}_{target}_{cost}",
        segment_id=source * 100_000 + target,
        parent_segment_id=source * 100_000 + target,
        from_node=source,
        to_node=target,
        distance_m=distance_m,
        speedLimit_kmh=50.0,
        frc=4,
        streetName="",
        edge_type=edge_type,
        clipped_ratio=1.0,
        weight_seconds=cost,
    )


def assert_path_cost(start: int, result_cost: float, path: list[WeightedEdge]) -> None:
    assert math.isclose(
        sum(item.weight_seconds for item in path), result_cost,
        rel_tol=1e-12, abs_tol=COST_TOL,
    )
    current = start
    for item in path:
        assert item.from_node == current
        current = item.to_node


def bellman_ford_cost(
    start: int,
    goal: int,
    adjacency: dict[int, list[WeightedEdge]],
    nodes: dict[int, tuple[float, float]],
) -> float | None:
    """Independent small-graph oracle that permits zero-weight edges."""
    distances = {node: math.inf for node in nodes}
    distances[start] = 0.0
    for _ in range(max(0, len(nodes) - 1)):
        changed = False
        for source, outgoing in adjacency.items():
            if not math.isfinite(distances.get(source, math.inf)):
                continue
            for item in outgoing:
                candidate = distances[source] + item.weight_seconds
                if candidate < distances.get(item.to_node, math.inf):
                    distances[item.to_node] = candidate
                    changed = True
        if not changed:
            break
    result = distances.get(goal, math.inf)
    return result if math.isfinite(result) else None


def test_reported_counterexample_cost_regression() -> None:
    # The audit's original replay edge list is not present in the repository.
    # This minimal graph reproduces the reported old-A* ordering and exact
    # objective costs: 0.949999975 versus the 0.941275 optimum.
    displacement_m = 0.2
    north_offset_deg = math.degrees(displacement_m / EARTH_RADIUS_M)
    nodes = {
        0: (0.0, 0.0),
        1: (0.0, 0.0),
        2: (0.0, north_offset_deg),
        3: (0.0, 0.0),
    }
    adjacency = {
        0: [
            edge(0, 1, 0.9, distance_m=0.01),
            edge(0, 2, 0.9, distance_m=0.01),
        ],
        1: [edge(1, 3, 0.049999975, distance_m=0.01)],
        2: [edge(2, 3, 0.041275, distance_m=0.01)],
    }
    scc = set(nodes)

    dijkstra_cost, _ = dijkstra(0, 3, adjacency, scc)
    astar_cost, astar_path = astar(0, 3, adjacency, scc, nodes, 1.0)

    legacy_early_goal_cost = (
        adjacency[0][0].weight_seconds + adjacency[1][0].weight_seconds
    )
    assert dijkstra_cost == pytest.approx(0.941275, abs=COST_TOL)
    assert legacy_early_goal_cost == pytest.approx(0.949999975, abs=COST_TOL)
    assert 0.9 + 0.5 * _haversine_m(*nodes[2], *nodes[3]) > legacy_early_goal_cost
    assert astar_cost == pytest.approx(dijkstra_cost, abs=COST_TOL)
    assert_path_cost(0, astar_cost, astar_path)


def test_asymmetric_directed_graph_matches_dijkstra() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0), 2: (0.02, 0.0), 3: (0.03, 0.0)}
    adjacency = {
        0: [edge(0, 1, 3.0), edge(0, 2, 20.0)],
        1: [edge(1, 0, 9.0), edge(1, 2, 2.0)],
        2: [edge(2, 3, 4.0)],
        3: [edge(3, 1, 1.0)],
    }
    d_cost, _ = dijkstra(0, 3, adjacency, set(nodes))
    a_cost, path = astar(0, 3, adjacency, set(nodes), nodes, V_MAX_MPS)
    assert a_cost == pytest.approx(d_cost, abs=COST_TOL)
    assert_path_cost(0, a_cost, path)


def test_parallel_edges_choose_an_optimal_cost() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0), 2: (0.02, 0.0)}
    adjacency = {
        0: [edge(0, 1, 8.0, key="expensive"), edge(0, 1, 1.25, key="cheap")],
        1: [edge(1, 2, 2.0)],
    }
    d_cost, _ = dijkstra(0, 2, adjacency, set(nodes))
    a_cost, path = astar(0, 2, adjacency, set(nodes), nodes, V_MAX_MPS)
    assert a_cost == pytest.approx(d_cost, abs=COST_TOL)
    assert [item.edge_key for item in path] == ["cheap", "1_2_2.0"]
    assert_path_cost(0, a_cost, path)


def test_alpha_uses_every_traversable_edge_before_search() -> None:
    nodes = {
        0: (0.0, 0.0),
        1: (0.0, 0.005),
        2: (0.0, 0.01),
        3: (1.0, 0.0),
        4: (1.0, 0.01),
    }
    adjacency = {
        0: [edge(0, 1, 100.0)],
        1: [edge(1, 2, 100.0)],
        2: [edge(2, 3, 1000.0)],
        3: [edge(3, 4, 0.001)],
        4: [edge(4, 0, 1000.0)],
    }
    heuristic, _ = _build_astar_heuristic(
        0, 2, adjacency, set(nodes), nodes
    )
    # The remote 3->4 edge is part of the SCC adjacency but is not needed by
    # the direct 0->1->2 route. It still bounds alpha for the whole search.
    assert heuristic(1) < 0.01


def test_stored_distances_shorter_than_haversine_are_safe() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0), 2: (0.02, 0.01)}
    short = edge(0, 1, 4.0, distance_m=0.01)
    assert short.distance_m < _haversine_m(*nodes[0], *nodes[1])
    adjacency = {0: [short, edge(0, 2, 10.0)], 1: [edge(1, 2, 1.0)]}
    d_cost, _ = dijkstra(0, 2, adjacency, set(nodes))
    a_cost, path = astar(0, 2, adjacency, set(nodes), nodes, V_MAX_MPS)
    assert a_cost == pytest.approx(d_cost, abs=COST_TOL)
    assert_path_cost(0, a_cost, path)


def test_equal_cost_alternatives_compare_cost_not_path_identity() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0), 2: (0.0, 0.01), 3: (0.02, 0.01)}
    adjacency = {
        0: [edge(0, 1, 2.0), edge(0, 2, 1.0)],
        1: [edge(1, 3, 3.0)],
        2: [edge(2, 3, 4.0)],
    }
    d_cost, _ = dijkstra(0, 3, adjacency, set(nodes))
    a_cost, path = astar(0, 3, adjacency, set(nodes), nodes, V_MAX_MPS)
    assert a_cost == pytest.approx(d_cost, abs=COST_TOL)
    assert a_cost == pytest.approx(5.0)
    assert_path_cost(0, a_cost, path)


def test_unreachable_destination_matches_dijkstra_error() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0), 2: (0.02, 0.0)}
    adjacency = {0: [edge(0, 1, 2.0)], 1: []}
    scc = set(nodes)
    with pytest.raises(ValueError, match="^UNREACHABLE$"):
        dijkstra(0, 2, adjacency, scc)
    with pytest.raises(ValueError, match="^UNREACHABLE$"):
        astar(0, 2, adjacency, scc, nodes, V_MAX_MPS)


def test_zero_weight_edges_and_cycles_match_independent_oracle() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.001, 0.0), 2: (0.002, 0.001)}
    adjacency = {
        0: [edge(0, 1, 0.0), edge(0, 2, 5.0)],
        1: [edge(1, 0, 0.0), edge(1, 2, 2.0)],
    }
    expected = bellman_ford_cost(0, 2, adjacency, nodes)
    a_cost, path = astar(0, 2, adjacency, set(nodes), nodes, V_MAX_MPS)
    assert expected == 2.0
    assert a_cost == pytest.approx(expected, abs=COST_TOL)
    assert_path_cost(0, a_cost, path)


def test_invalid_edge_weights_are_rejected_before_search() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0)}
    for invalid_cost in (float("nan"), float("inf"), -1.0, -float("inf")):
        adjacency = {0: [edge(0, 1, invalid_cost)]}
        with pytest.raises(ValueError, match="^INVALID_EDGE_COST$"):
            astar(0, 1, adjacency, set(nodes), nodes, V_MAX_MPS)

    # The goal is available directly, but an invalid edge elsewhere in the SCC
    # must still be rejected during the complete bound prepass.
    all_nodes = {0: (0.0, 0.0), 1: (0.01, 0.0), 2: (0.02, 0.0), 3: (0.03, 0.0)}
    adjacency = {
        0: [edge(0, 1, 1.0)],
        1: [edge(1, 2, 1.0)],
        2: [edge(2, 3, float("nan"))],
        3: [edge(3, 0, 1.0)],
    }
    with pytest.raises(ValueError, match="^INVALID_EDGE_COST$"):
        astar(0, 1, adjacency, set(all_nodes), all_nodes, V_MAX_MPS)


@pytest.mark.parametrize("invalid_v_max", [float("nan"), float("inf"), 0.0, -1.0, None])
def test_non_finite_or_non_positive_v_max_is_rejected(invalid_v_max: object) -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0)}
    with pytest.raises(ValueError, match="^INVALID_V_MAX_MPS$"):
        astar(0, 1, {0: [edge(0, 1, 1.0)]}, set(nodes), nodes, invalid_v_max)  # type: ignore[arg-type]


def test_start_and_goal_must_be_in_scc_and_node_map() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0), 2: (0.02, 0.0)}
    adjacency = {0: [edge(0, 1, 1.0)]}
    with pytest.raises(ValueError, match="^ORIGIN_OUTSIDE_SCC$"):
        astar(0, 1, adjacency, {1}, nodes, V_MAX_MPS)
    with pytest.raises(ValueError, match="^DESTINATION_OUTSIDE_SCC$"):
        astar(0, 1, adjacency, {0}, nodes, V_MAX_MPS)
    with pytest.raises(ValueError, match="^ORIGIN_NOT_IN_GRAPH$"):
        astar(2, 1, adjacency, {1, 2}, nodes={1: nodes[1]}, v_max_mps=V_MAX_MPS)
    with pytest.raises(ValueError, match="^DESTINATION_NOT_IN_GRAPH$"):
        astar(0, 2, adjacency, {0, 2}, nodes={0: nodes[0]}, v_max_mps=V_MAX_MPS)


@pytest.mark.parametrize(
    "bad_coordinate",
    [None, (float("nan"), 0.0), (0.0, float("inf")), (181.0, 0.0), (0.0, 91.0), (0.0,)],
)
def test_malformed_or_missing_intermediate_coordinates_fall_back_to_zero(
    bad_coordinate: object,
) -> None:
    nodes: dict[int, object] = {0: (0.0, 0.0), 1: bad_coordinate, 2: (0.02, 0.0)}
    adjacency = {0: [edge(0, 1, 1.0)], 1: [edge(1, 2, 2.0)]}
    # Intermediate coordinates are not needed for correctness when h=0.
    a_cost, path = astar(0, 2, adjacency, set(nodes), nodes, V_MAX_MPS)  # type: ignore[arg-type]
    assert a_cost == pytest.approx(3.0)
    assert_path_cost(0, a_cost, path)


def test_missing_intermediate_node_coordinates_fall_back_to_zero() -> None:
    nodes = {0: (0.0, 0.0), 2: (0.02, 0.0)}
    adjacency = {0: [edge(0, 1, 1.0)], 1: [edge(1, 2, 2.0)]}
    a_cost, path = astar(0, 2, adjacency, {0, 1, 2}, nodes, V_MAX_MPS)
    assert a_cost == pytest.approx(3.0)
    assert_path_cost(0, a_cost, path)


def test_invalid_adjacency_references_are_rejected() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0)}
    malformed = edge(1, 1, 1.0)
    with pytest.raises(ValueError, match="^INVALID_ADJACENCY$"):
        astar(0, 1, {0: [malformed]}, set(nodes), nodes, V_MAX_MPS)
    with pytest.raises(ValueError, match="^INVALID_ADJACENCY$"):
        astar(0, 1, {0: [edge(0, 99, 1.0)]}, set(nodes), nodes, V_MAX_MPS)


def test_accumulated_path_cost_overflow_is_rejected() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.0, 0.0), 2: (0.0, 0.0)}
    adjacency = {
        0: [edge(0, 1, 1.0e308)],
        1: [edge(1, 2, 1.0e308)],
    }
    with pytest.raises(ValueError, match="^INVALID_PATH_COST$"):
        astar(0, 2, adjacency, set(nodes), nodes, V_MAX_MPS)


def test_predecessor_cycle_is_reported_defensively() -> None:
    one_to_two = edge(1, 2, 1.0)
    two_to_one = edge(2, 1, 1.0)
    predecessors = {2: (1, one_to_two), 1: (2, two_to_one)}
    with pytest.raises(ValueError, match="^INVALID_PREDECESSOR_CHAIN$"):
        _reconstruct_astar_path(0, 2, predecessors)


def test_stale_heap_entries_are_skipped_and_measured() -> None:
    nodes = {node: (node * 0.01, 0.0) for node in range(4)}
    adjacency = {
        0: [edge(0, 1, 5.0), edge(0, 2, 1.0)],
        1: [edge(1, 3, 100.0)],
        2: [edge(2, 1, 1.0), edge(2, 3, 1000.0)],
    }
    cost, path, diagnostics = _astar_with_diagnostics(
        0, 3, adjacency, set(nodes), nodes, V_MAX_MPS
    )
    assert cost == pytest.approx(102.0)
    assert diagnostics.stale_entries >= 1
    assert diagnostics.heap_pushes >= 1
    assert diagnostics.expanded_nodes >= 1
    assert diagnostics.search_seconds >= 0.0
    assert diagnostics.heuristic_seconds >= 0.0
    assert_path_cost(0, cost, path)


def test_admissible_inconsistent_heuristic_reopens_a_node() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.01, 0.0), 2: (0.02, 0.0), 3: (0.03, 0.0)}
    adjacency = {
        0: [edge(0, 1, 3.0), edge(0, 2, 1.0)],
        1: [edge(1, 3, 1.0)],
        2: [edge(2, 1, 1.0)],
    }
    # h(2)=2 is admissible (the true remaining cost is 2), but inconsistent
    # on 2->1 because h(2) > cost(2,1) + h(1).
    injected_h = {0: 0.0, 1: 0.0, 2: 2.0, 3: 0.0}
    cost, path, diagnostics = _run_astar_search(
        0, 3, adjacency, set(nodes), lambda node: injected_h[node]
    )
    assert cost == pytest.approx(3.0)
    assert diagnostics.reopened_nodes >= 1
    assert_path_cost(0, cost, path)


def test_deterministic_randomized_graphs_match_dijkstra_or_reference() -> None:
    rng = random.Random(20261130)

    for allow_zero in (False, True):
        for graph_index in range(8):
            node_count = 7
            nodes = {
                node: (rng.uniform(-0.1, 0.1), rng.uniform(-0.1, 0.1))
                for node in range(node_count)
            }
            adjacency: dict[int, list[WeightedEdge]] = {node: [] for node in nodes}
            for source in nodes:
                for target in nodes:
                    if source == target or rng.random() >= 0.28:
                        continue
                    if allow_zero and (source + target + graph_index) % 7 == 0:
                        cost = 0.0
                    else:
                        cost = rng.uniform(0.01, 25.0)
                    adjacency[source].append(edge(source, target, cost))

            scc = set(nodes)
            for origin in nodes:
                for destination in nodes:
                    expected = bellman_ford_cost(origin, destination, adjacency, nodes)
                    if expected is None:
                        with pytest.raises(ValueError, match="^UNREACHABLE$"):
                            astar(origin, destination, adjacency, scc, nodes, V_MAX_MPS)
                        if not allow_zero:
                            with pytest.raises(ValueError, match="^UNREACHABLE$"):
                                dijkstra(origin, destination, adjacency, scc)
                        continue

                    actual, path = astar(
                        origin, destination, adjacency, scc, nodes, V_MAX_MPS
                    )
                    assert actual == pytest.approx(expected, rel=1e-10, abs=COST_TOL)
                    assert_path_cost(origin, actual, path)

                    if not allow_zero:
                        d_cost, d_path = dijkstra(
                            origin, destination, adjacency, scc
                        )
                        assert actual == pytest.approx(d_cost, abs=COST_TOL)
                        assert_path_cost(origin, d_cost, d_path)


def _alpha_from_heuristic(adjacency, scc, nodes) -> float:
    heuristic, _ = _build_astar_heuristic(0, 2, adjacency, scc, nodes)
    return heuristic(0) / _haversine_m(*nodes[0], *nodes[2])


def test_immutable_snapshot_alpha_cache_matches_uncached_calculation() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.0, 0.01), 2: (0.0, 0.02)}
    adjacency = {
        0: [edge(0, 1, 100.0)],
        1: [edge(1, 2, 50.0)],
        2: [edge(2, 0, 100.0)],
    }
    expected = _alpha_from_heuristic(adjacency, set(nodes), nodes)
    snapshot = WeightedAdjacencySnapshot(adjacency)
    immutable_scc = _ImmutableSCC(nodes)
    immutable_nodes = _ImmutableNodeCoordinates(nodes)
    _clear_astar_alpha_cache()

    cold_diagnostics = _AStarDiagnostics()
    cold_heuristic, _ = _build_astar_heuristic(
        0, 2, snapshot, immutable_scc, immutable_nodes, cold_diagnostics
    )
    cold_alpha = cold_heuristic(0) / _haversine_m(*nodes[0], *nodes[2])

    warm_diagnostics = _AStarDiagnostics()
    warm_heuristic, _ = _build_astar_heuristic(
        0, 2, snapshot, immutable_scc, immutable_nodes, warm_diagnostics
    )
    warm_alpha = warm_heuristic(0) / _haversine_m(*nodes[0], *nodes[2])

    assert cold_alpha == expected
    assert warm_alpha == cold_alpha
    assert cold_diagnostics.alpha_cache_hits == 0
    assert warm_diagnostics.alpha_cache_hits == 1
    assert cold_diagnostics.alpha_seconds > 0.0
    assert warm_diagnostics.alpha_seconds >= 0.0
    with pytest.raises(TypeError):
        snapshot[0] = ()
    with pytest.raises(AttributeError):
        snapshot[0][0].weight_seconds = 1.0
    with pytest.raises(TypeError):
        immutable_scc.add(4)


def test_cached_alpha_falls_back_for_missing_query_coordinate() -> None:
    nodes = {
        0: (0.0, 0.0),
        1: (0.0, 0.01),
        2: (0.0, 0.02),
        3: (float("nan"), 0.0),
    }
    snapshot = WeightedAdjacencySnapshot({
        0: [edge(0, 1, 100.0)],
        1: [edge(1, 2, 50.0)],
        2: [edge(2, 0, 100.0)],
        3: [],
    })
    immutable_scc = _ImmutableSCC(nodes)
    immutable_nodes = _ImmutableNodeCoordinates(nodes)
    _clear_astar_alpha_cache()

    _build_astar_heuristic(0, 2, snapshot, immutable_scc, immutable_nodes)
    diagnostics = _AStarDiagnostics()
    heuristic, _ = _build_astar_heuristic(
        3, 2, snapshot, immutable_scc, immutable_nodes, diagnostics
    )

    assert diagnostics.alpha_cache_hits == 1
    assert heuristic(3) == 0.0


def test_weight_and_traversability_changes_use_distinct_alpha_entries() -> None:
    nodes = {
        0: (0.0, 0.0),
        1: (0.0, 0.01),
        2: (0.0, 0.02),
        3: (1.0, 0.0),
    }
    immutable_nodes = _ImmutableNodeCoordinates(nodes)
    scc_all = _ImmutableSCC(nodes)
    _clear_astar_alpha_cache()

    base_adjacency = {
        0: [edge(0, 1, 100.0)],
        1: [edge(1, 2, 100.0)],
        2: [edge(2, 0, 100.0)],
        3: [edge(3, 0, 0.001)],
    }
    base_snapshot = WeightedAdjacencySnapshot(base_adjacency)
    base_alpha = _alpha_from_heuristic(base_snapshot, scc_all, immutable_nodes)

    changed_weights = {
        source: [edge(item.from_node, item.to_node, item.weight_seconds * 2.0)
                 for item in outgoing]
        for source, outgoing in base_adjacency.items()
    }
    changed_snapshot = WeightedAdjacencySnapshot(changed_weights)
    changed_alpha = _alpha_from_heuristic(
        changed_snapshot, scc_all, immutable_nodes
    )
    assert changed_alpha > base_alpha

    scc_without_remote_source = _ImmutableSCC({0, 1, 2})
    reduced_scc_alpha = _alpha_from_heuristic(
        base_snapshot, scc_without_remote_source, immutable_nodes
    )
    assert reduced_scc_alpha > base_alpha

    invalid_snapshot = WeightedAdjacencySnapshot({
        0: [edge(0, 1, float("nan"))],
        1: [edge(1, 2, 1.0)],
        2: [edge(2, 0, 1.0)],
    })
    with pytest.raises(ValueError, match="^INVALID_EDGE_COST$"):
        _build_astar_heuristic(
            0, 2, invalid_snapshot, _ImmutableSCC({0, 1, 2}), immutable_nodes
        )


def test_concurrent_alpha_requests_keep_different_snapshots_isolated() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.0, 0.01), 2: (0.0, 0.02)}
    immutable_nodes = _ImmutableNodeCoordinates(nodes)
    immutable_scc = _ImmutableSCC(nodes)
    snapshots = []
    expected_alphas = []
    for scale in (0.5, 4.0):
        adjacency = {
            0: [edge(0, 1, 100.0 * scale)],
            1: [edge(1, 2, 50.0 * scale)],
            2: [edge(2, 0, 100.0 * scale)],
        }
        snapshots.append(WeightedAdjacencySnapshot(adjacency))
        expected_alphas.append(_alpha_from_heuristic(
            adjacency, set(nodes), nodes
        ))

    _clear_astar_alpha_cache()

    def query(index: int) -> float:
        snapshot_index = index % len(snapshots)
        heuristic, _ = _build_astar_heuristic(
            0,
            2,
            snapshots[snapshot_index],
            immutable_scc,
            immutable_nodes,
            _AStarDiagnostics(),
        )
        return heuristic(0) / _haversine_m(*nodes[0], *nodes[2])

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(query, range(64)))

    for index, alpha in enumerate(results):
        assert alpha == expected_alphas[index % len(expected_alphas)]


def test_alpha_cache_uses_bounded_lru_eviction() -> None:
    nodes = {0: (0.0, 0.0), 1: (0.0, 0.01), 2: (0.0, 0.02)}
    immutable_nodes = _ImmutableNodeCoordinates(nodes)
    immutable_scc = _ImmutableSCC(nodes)
    _clear_astar_alpha_cache()

    for index in range(_ASTAR_ALPHA_CACHE_CAPACITY + 5):
        snapshot = WeightedAdjacencySnapshot({
            0: [edge(0, 1, 1.0 + index)],
            1: [edge(1, 2, 2.0)],
            2: [edge(2, 0, 3.0)],
        })
        _build_astar_heuristic(
            0, 2, snapshot, immutable_scc, immutable_nodes
        )

    with _ASTAR_ALPHA_CACHE_LOCK:
        assert len(_ASTAR_ALPHA_CACHE) == _ASTAR_ALPHA_CACHE_CAPACITY
