from types import SimpleNamespace

from backend.api import (
    _route_candidate_segment_ids,
    _tomtom_route_query_limit,
)


def test_route_candidate_ids_are_valid_deduplicated_and_round_robin():
    routes = [
        SimpleNamespace(path=[
            {"segmentId": 1, "edge_type": "observed"},
            {"segmentId": 2, "edge_type": "observed"},
            {"segmentId": 90, "parent_segment_id": 3, "edge_type": "synthetic_reverse"},
        ]),
        SimpleNamespace(path=[
            {"segmentId": 2, "edge_type": "observed"},
            {"segmentId": 4, "edge_type": "observed"},
        ]),
        SimpleNamespace(path=[
            {"segmentId": 5, "edge_type": "observed"},
            {"segmentId": 6, "edge_type": "observed"},
        ]),
    ]

    assert _route_candidate_segment_ids(routes, {1, 2, 3, 4, 5, 6}) == [
        1, 2, 5, 4, 6, 3,
    ]


def test_route_candidate_query_budget_tracks_configured_rate_and_respects_cap():
    assert _tomtom_route_query_limit(SimpleNamespace(requests_per_second=5.0)) == 20
    assert _tomtom_route_query_limit(SimpleNamespace(requests_per_second=2.0)) == 8
    assert _tomtom_route_query_limit(SimpleNamespace(requests_per_second=100.0)) == 80
    assert _tomtom_route_query_limit(SimpleNamespace(requests_per_second=0.0)) == 20
    assert _tomtom_route_query_limit(object()) == 20
