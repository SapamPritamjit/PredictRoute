"""Tests for POST /route API endpoint.

Covers all six required categories:
  1. Successful route request
  2. Invalid coordinates
  3. Out-of-range snap
  4. Unreachable route
  5. Invalid departure date / mode
  6. Prediction / routing failure handling

Requires model + graph artifacts on disk (same as R4/R7 tests).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from backend.api import app

# ── Shared test client ────────
# The ``client`` fixture no longer manually injects the fake — the
# ``_ensure_fake_tomtom_client`` autouse fixture in ``conftest.py`` handles
# that automatically.  This fixture remains module-scoped so the graph + model
# are loaded once, and the autouse fixture ensures the fake client is active
# during the entire module's TestClient lifespan.
@pytest.fixture(scope="module")
def client():
    from unittest.mock import MagicMock
    import backend.api as api_mod

    # Mock TomTom to prevent real API calls during tests
    mock_tomtom = MagicMock()
    mock_tomtom.available = False  # simulate no API access
    mock_tomtom.get_flow_for_segments.return_value = {}
    original_tomtom = api_mod._tomtom_client
    api_mod._tomtom_client = mock_tomtom

    try:
        with pytest.MonkeyPatch.context() as env_patch:
            env_patch.setenv("TOMTOM_API_KEY", "fake_key_for_testing")
            with TestClient(app) as c:
                yield c
    finally:
        api_mod._tomtom_client = original_tomtom


# ── Test data ────────────────────────────────────────────────
DELHI_ORIGIN = {"lat": 28.6139, "lon": 77.2090}
DELHI_DEST = {"lat": 28.6280, "lon": 77.2195}
DEMO_ORIGIN = {"lat": 28.5692, "lon": 77.2090}  # Delhi demo location
AIIMS_DEST = {"lat": 28.5643, "lon": 77.2155}   # ~491m from nearest node
LONDON = {"lat": 51.5074, "lon": -0.1278}
# First Photon results for the named places in the reported route test.
LOTUS_TEMPLE = {"lat": 28.5533633, "lon": 77.2586061}
LOTUS_TEMPLE_ROAD = {"lat": 28.5530165, "lon": 77.2618916}
CONNAUGHT_PLACE = {"lat": 28.6317695, "lon": 77.2193804}
REPLAY_DT = "2024-08-27 08:00"
FORECAST_DT = "2024-09-01 08:00"


def _base_payload(**overrides):
    p = {
        "origin_lat": DELHI_ORIGIN["lat"],
        "origin_lon": DELHI_ORIGIN["lon"],
        "dest_lat": DELHI_DEST["lat"],
        "dest_lon": DELHI_DEST["lon"],
        "departure_datetime": REPLAY_DT,
        "mode": "replay",
    }
    p.update(overrides)
    return p


# ═══════════════════════════════════════════════════════════════
# 1. Successful route request
# ═══════════════════════════════════════════════════════════════
class TestSuccessfulRoute:
    def test_replay_route(self, client):
        resp = client.post("/route", json=_base_payload())
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "success"
        assert data["distance_km"] >= 0
        assert data["eta_minutes"] >= 0
        assert data["search_time_seconds"] >= 0
        assert isinstance(data["route"], list)
        assert len(data["route"]) > 0

    def test_forecast_route(self, client):
        resp = client.post("/route", json=_base_payload(
            departure_datetime=FORECAST_DT, mode="forecast",
        ))
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "success"

    def test_auto_mode_replay(self, client):
        resp = client.post("/route", json=_base_payload(mode=None))
        assert resp.status_code == 200
        assert resp.json()["status"] == "success"

    def test_auto_mode_forecast(self, client):
        resp = client.post("/route", json=_base_payload(
            departure_datetime=FORECAST_DT, mode=None,
        ))
        assert resp.status_code == 200
        assert resp.json()["status"] == "success"

    def test_response_fields_complete(self, client):
        resp = client.post("/route", json=_base_payload())
        data = resp.json()
        required = [
            "status", "origin", "destination",
            "distance_km", "eta_minutes", "search_time_seconds",
            "mean_ratio", "max_ratio", "synthetic_reverse_edges",
            "origin_snap_distance_m", "destination_snap_distance_m",
            "destinationSnapFallback",
            "warnings", "route",
            # Traffic metadata
            "trafficSource", "trafficDataAvailable", "trafficIncidentCount",
            "trafficSegmentsQueried", "trafficSegmentsMatched",
        ]
        for field in required:
            assert field in data, f"Missing field: {field}"

        # Traffic fields should have expected types
        assert isinstance(data["trafficSource"], str)
        assert isinstance(data["trafficDataAvailable"], bool)
        assert isinstance(data["trafficIncidentCount"], int)
        assert isinstance(data["destinationSnapFallback"], bool)

        for key in ("latitude", "longitude", "node_id"):
            assert key in data["origin"], f"Missing origin.{key}"
            assert key in data["destination"], f"Missing destination.{key}"
        # Actual destination coordinates should always be present
        assert "actual_latitude" in data["destination"]
        assert "actual_longitude" in data["destination"]

    def test_same_origin_destination(self, client):
        resp = client.post("/route", json=_base_payload(
            dest_lat=DELHI_ORIGIN["lat"],
            dest_lon=DELHI_ORIGIN["lon"],
        ))
        assert resp.status_code == 200
        data = resp.json()
        assert data["distance_km"] == 0.0
        assert data["eta_minutes"] == 0.0

    def test_ratios_in_range(self, client):
        resp = client.post("/route", json=_base_payload())
        data = resp.json()
        assert 0.5 <= data["mean_ratio"] <= 3.721
        assert 0.5 <= data["max_ratio"] <= 3.721

    def test_warnings_present(self, client):
        resp = client.post("/route", json=_base_payload())
        data = resp.json()
        assert isinstance(data["warnings"], list)
        assert len(data["warnings"]) >= 1

    def test_route_edges_have_expected_fields(self, client):
        resp = client.post("/route", json=_base_payload())
        data = resp.json()
        if data["route"]:
            edge = data["route"][0]
            for key in ("segmentId", "edge_type", "distance_m",
                        "speedLimit_kmh", "ratio", "weight_seconds"):
                assert key in edge, f"Missing route edge field: {key}"


# ═══════════════════════════════════════════════════════════════
# 2. Invalid coordinates
# ═══════════════════════════════════════════════════════════════
class TestInvalidCoordinates:
    @pytest.mark.parametrize("field,value", [
        ("origin_lat", 91),
        ("origin_lat", -91),
        ("origin_lon", 181),
        ("origin_lon", -181),
        ("dest_lat", 91),
        ("dest_lat", -91),
        ("dest_lon", 181),
        ("dest_lon", -181),
    ])
    def test_coordinate_out_of_range(self, client, field, value):
        resp = client.post("/route", json=_base_payload(**{field: value}))
        assert resp.status_code == 422

    def test_missing_required_field(self, client):
        resp = client.post("/route", json={
            "origin_lat": 28.6,
            "departure_datetime": REPLAY_DT,
        })
        assert resp.status_code == 422

    @pytest.mark.parametrize("value", ["abc", None])
    def test_non_numeric_coordinate(self, client, value):
        resp = client.post("/route", json=_base_payload(origin_lat=value))
        assert resp.status_code == 422

    @pytest.mark.parametrize("value", [True, False])
    def test_boolean_coordinate_returns_422(self, client, value):
        resp = client.post("/route", json=_base_payload(origin_lat=value))
        assert resp.status_code == 422
        assert "detail" in resp.json()

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("origin_lat", float("nan")),
            ("origin_lon", float("inf")),
            ("dest_lat", float("-inf")),
            ("dest_lon", float("nan")),
        ],
    )
    def test_non_finite_coordinate(self, client, field, value):
        payload = _base_payload(**{field: value})
        resp = client.post(
            "/route",
            content=json.dumps(payload),
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 422
        assert "finite" in str(resp.json()["detail"]).lower()

    def test_empty_body(self, client):
        resp = client.post("/route", json={})
        assert resp.status_code == 422


# ═══════════════════════════════════════════════════════════════
# 3. Out-of-range snap (beyond 400 m)
# ═══════════════════════════════════════════════════════════════
class TestOutOfRangeSnap:
    def test_origin_too_far(self, client):
        resp = client.post("/route", json=_base_payload(
            origin_lat=LONDON["lat"], origin_lon=LONDON["lon"],
        ))
        assert resp.status_code == 400
        assert "snap radius" in resp.json()["detail"].lower()

    def test_destination_too_far(self, client):
        resp = client.post("/route", json=_base_payload(
            dest_lat=LONDON["lat"], dest_lon=LONDON["lon"],
        ))
        assert resp.status_code == 400
        assert "snap radius" in resp.json()["detail"].lower()

    def test_both_too_far(self, client):
        resp = client.post("/route", json=_base_payload(
            origin_lat=LONDON["lat"], origin_lon=LONDON["lon"],
            dest_lat=LONDON["lat"], dest_lon=LONDON["lon"],
        ))
        assert resp.status_code == 400
        assert "Origin" in resp.json()["detail"]


class TestLotusTempleGraphCoverage:
    def test_lotus_temple_centroid_fails_closed_outside_400m_snap_radius(self, client):
        resp = client.post("/route", json=_base_payload(
            origin_lat=LOTUS_TEMPLE["lat"], origin_lon=LOTUS_TEMPLE["lon"],
            dest_lat=CONNAUGHT_PLACE["lat"], dest_lon=CONNAUGHT_PLACE["lon"],
        ))
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert "Origin" in detail
        assert "516 m away" in detail
        assert "400 m snap radius" in detail

    def test_lotus_temple_road_result_routes_without_relaxing_snap_radius(self, client):
        resp = client.post("/route", json=_base_payload(
            origin_lat=LOTUS_TEMPLE_ROAD["lat"], origin_lon=LOTUS_TEMPLE_ROAD["lon"],
            dest_lat=CONNAUGHT_PLACE["lat"], dest_lon=CONNAUGHT_PLACE["lon"],
        ))
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "success"
        assert data["origin_snap_distance_m"] < 400.0
        assert data["destination_snap_distance_m"] < 400.0
        assert data["distance_km"] > 0


# ═══════════════════════════════════════════════════════════════
# 3b. Destination snap fallback (400-600 m)
# ═══════════════════════════════════════════════════════════════
class TestDestinationSnapFallback:
    def test_dest_within_400m_normal_snap(self, client):
        resp = client.post("/route", json=_base_payload())
        assert resp.status_code == 200
        data = resp.json()
        assert data["destinationSnapFallback"] is False
        assert data["destination_snap_distance_m"] <= 400.0
        # For normal snap, actual coords should match snapped coords (within tolerance)
        assert abs(data["destination"]["actual_latitude"] - data["destination"]["latitude"]) < 0.001
        assert abs(data["destination"]["actual_longitude"] - data["destination"]["longitude"]) < 0.001

    def test_dest_between_400_600m_fallback_snap(self, client):
        resp = client.post("/route", json=_base_payload(
            dest_lat=AIIMS_DEST["lat"], dest_lon=AIIMS_DEST["lon"],
        ))
        assert resp.status_code == 200
        data = resp.json()
        assert data["destinationSnapFallback"] is True
        assert data["destination_snap_distance_m"] > 400.0
        assert data["destination_snap_distance_m"] <= 600.0
        assert data["distance_km"] > 0
        assert len(data["route"]) > 0

    def test_dest_beyond_600m_rejected(self, client):
        resp = client.post("/route", json=_base_payload(
            dest_lat=LONDON["lat"], dest_lon=LONDON["lon"],
        ))
        assert resp.status_code == 400
        assert "snap radius" in resp.json()["detail"].lower()

    def test_origin_still_400m_limit(self, client):
        resp = client.post("/route", json=_base_payload(
            origin_lat=AIIMS_DEST["lat"], origin_lon=AIIMS_DEST["lon"],
        ))
        assert resp.status_code == 400
        assert "Origin" in resp.json()["detail"]
        assert "snap radius" in resp.json()["detail"].lower()

    def test_demo_origin_with_aiims_dest(self, client):
        resp = client.post("/route", json=_base_payload(
            origin_lat=DEMO_ORIGIN["lat"], origin_lon=DEMO_ORIGIN["lon"],
            dest_lat=AIIMS_DEST["lat"], dest_lon=AIIMS_DEST["lon"],
        ))
        assert resp.status_code == 200
        data = resp.json()
        assert data["destinationSnapFallback"] is True
        assert data["destination_snap_distance_m"] > 400.0
        assert data["destination_snap_distance_m"] <= 600.0
        # Actual destination coordinates should match the input, not the snapped node
        assert data["destination"]["actual_latitude"] == AIIMS_DEST["lat"]
        assert data["destination"]["actual_longitude"] == AIIMS_DEST["lon"]
        # Route should extend to actual destination
        route_coords = data.get("route_coordinates", [])
        if route_coords:
            last_coord = route_coords[-1]
            assert abs(last_coord[0] - AIIMS_DEST["lat"]) < 0.001
            assert abs(last_coord[1] - AIIMS_DEST["lon"]) < 0.001

    def test_origin_no_fallback_flag(self, client):
        resp = client.post("/route", json=_base_payload())
        assert resp.status_code == 200
        data = resp.json()
        assert "destinationSnapFallback" in data


# ═══════════════════════════════════════════════════════════════
# 4. Unreachable route
# ═══════════════════════════════════════════════════════════════
class TestUnreachableRoute:
    def test_unreachable_returns_400(self, client):
        with patch("backend.route.dijkstra", side_effect=ValueError("UNREACHABLE")):
            resp = client.post("/route", json=_base_payload())
            assert resp.status_code == 400
            assert "Routing error" in resp.json()["detail"]
            assert "UNREACHABLE" in resp.json()["detail"]

    def test_origin_outside_scc_returns_400(self, client):
        with patch("backend.route.dijkstra",
                   side_effect=ValueError("ORIGIN_OUTSIDE_SCC")):
            resp = client.post("/route", json=_base_payload())
            assert resp.status_code == 400
            assert "ORIGIN_OUTSIDE_SCC" in resp.json()["detail"]

    def test_dest_outside_scc_returns_400(self, client):
        with patch("backend.route.dijkstra",
                   side_effect=ValueError("DESTINATION_OUTSIDE_SCC")):
            resp = client.post("/route", json=_base_payload())
            assert resp.status_code == 400
            assert "DESTINATION_OUTSIDE_SCC" in resp.json()["detail"]


# ═══════════════════════════════════════════════════════════════
# 5. Invalid departure date / mode
# ═══════════════════════════════════════════════════════════════
class TestInvalidDepartureDate:
    def test_date_before_replay_start(self, client):
        resp = client.post("/route", json=_base_payload(
            departure_datetime="2024-08-01 08:00", mode="replay",
        ))
        assert resp.status_code == 422

    def test_has_timezone(self, client):
        resp = client.post("/route", json=_base_payload(
            departure_datetime="2024-08-27 08:00+05:30",
        ))
        assert resp.status_code == 422

    def test_not_on_hour(self, client):
        resp = client.post("/route", json=_base_payload(
            departure_datetime="2024-08-27 08:30",
        ))
        assert resp.status_code == 422

    def test_garbage_datetime(self, client):
        resp = client.post("/route", json=_base_payload(
            departure_datetime="not-a-date",
        ))
        assert resp.status_code == 422


class TestInvalidMode:
    def test_invalid_mode_string(self, client):
        resp = client.post("/route", json=_base_payload(mode="walking"))
        assert resp.status_code == 422
        assert "Invalid mode" in resp.json()["detail"]

    def test_replay_mode_on_forecast_date(self, client):
        resp = client.post("/route", json=_base_payload(
            departure_datetime=FORECAST_DT, mode="replay",
        ))
        assert resp.status_code == 422
        assert "replay" in resp.json()["detail"].lower()

    def test_forecast_mode_on_replay_date(self, client):
        resp = client.post("/route", json=_base_payload(
            departure_datetime=REPLAY_DT, mode="forecast",
        ))
        assert resp.status_code == 422
        assert "forecast" in resp.json()["detail"].lower()

    def test_auto_mode_rejects_before_replay(self, client):
        resp = client.post("/route", json=_base_payload(
            departure_datetime="2024-08-01 08:00", mode=None,
        ))
        assert resp.status_code == 422


# ═══════════════════════════════════════════════════════════════
# 6. Prediction / routing failure handling
# ═══════════════════════════════════════════════════════════════
class TestPredictionFailure:
    def test_prediction_error_returns_422(self, client):
        from backend.predict_snapshot import SnapshotError
        with patch(
            "backend.predict_snapshot.predict_snapshot",
            side_effect=SnapshotError("test prediction failure"),
        ):
            resp = client.post("/route", json=_base_payload())
            assert resp.status_code == 422
            assert "Prediction error" in resp.json()["detail"]

    def test_missing_optional_replay_artifact_is_controlled_and_forecast_still_works(
        self, client, monkeypatch, tmp_path
    ):
        import backend.api as api_mod

        stack = api_mod._stack
        assert stack is not None
        monkeypatch.setattr(stack, "_replay_ds", None)
        monkeypatch.setattr(stack, "lookups_dir", str(tmp_path))

        replay_response = client.post("/route", json=_base_payload())
        assert replay_response.status_code == 422
        replay_detail = replay_response.json()["detail"]
        assert "optional artifact" in replay_detail
        assert "replay_features.parquet" in replay_detail
        assert "Traceback" not in replay_response.text
        assert "FileNotFoundError" not in replay_response.text

        forecast_response = client.post(
            "/route",
            json=_base_payload(departure_datetime=FORECAST_DT, mode="forecast"),
        )
        assert forecast_response.status_code == 200
        assert forecast_response.json()["status"] == "success"

    def test_graph_weighting_error_returns_500(self, client):
        from backend.route import GraphLoadError
        with patch(
            "backend.route.join_snapshot_and_weight",
            side_effect=GraphLoadError("test weighting failure"),
        ):
            resp = client.post("/route", json=_base_payload())
            assert resp.status_code == 500
            assert "Graph weighting error" in resp.json()["detail"]

    def test_model_not_loaded_returns_503(self, client):
        import backend.api as api_mod
        old_stack = api_mod._stack
        try:
            api_mod._stack = None
            resp = client.post("/route", json=_base_payload())
            assert resp.status_code == 503
            assert "Model artifacts" in resp.json()["detail"]
        finally:
            api_mod._stack = old_stack

    def test_graph_not_loaded_returns_503(self, client):
        import backend.api as api_mod
        old_graph = api_mod._graph
        try:
            api_mod._graph = None
            resp = client.post("/route", json=_base_payload())
            assert resp.status_code == 503
            assert "Graph artifacts" in resp.json()["detail"]
        finally:
            api_mod._graph = old_graph


class TestValidationErrorSanitizer:
    def test_sanitizes_nested_non_finite_values_without_mutating_input(self):
        import math

        from backend.api import _sanitize_validation_data

        nan_value = float("nan")
        positive_infinity = float("inf")
        negative_infinity = float("-inf")
        finite_value = 12.5
        original = {
            "input": [
                nan_value,
                {"positive": positive_infinity, "nested": [negative_infinity, finite_value]},
            ]
        }

        sanitized = _sanitize_validation_data(original)

        assert sanitized == {
            "input": [
                "NaN",
                {"positive": "Infinity", "nested": ["-Infinity", finite_value]},
            ]
        }
        assert sanitized is not original
        assert sanitized["input"] is not original["input"]
        assert sanitized["input"][1] is not original["input"][1]
        assert sanitized["input"][1]["nested"][1] is finite_value
        assert math.isnan(original["input"][0])
        assert math.isinf(original["input"][1]["positive"])
        assert original["input"][1]["nested"][0] == negative_infinity


# ═══════════════════════════════════════════════════════════════
# 7. TomTom test-isolation regression
# ═══════════════════════════════════════════════════════════════
class TestTomTomIsolationRegression:
    """Regression tests proving the fake TomTom client is used whenever
    the FastAPI application is started via TestClient, regardless of test
    execution order or module boundaries."""

    def test_restore_application_state_preserves_preexisting_values(self):
        from backend.test.conftest import (
            _APPLICATION_STATE_ATTRS,
            _capture_application_state,
            _restore_application_state,
        )
        import backend.api as api_mod

        original_state = _capture_application_state()
        changed_state = {name: object() for name in _APPLICATION_STATE_ATTRS}
        try:
            for name, value in changed_state.items():
                setattr(api_mod, name, value)
            _restore_application_state(original_state)

            assert all(
                getattr(api_mod, name) is original_state[name]
                for name in _APPLICATION_STATE_ATTRS
            )
        finally:
            _restore_application_state(original_state)

    def test_fake_client_used_when_test_client_constructed(self, client):
        """Verify that _tomtom_client is a FakeTomTomClient during the test."""
        import backend.api as api_mod
        from backend.test.conftest import FakeTomTomClient

        assert isinstance(api_mod._tomtom_client, FakeTomTomClient), (
            "FAIL: _tomtom_client is not a FakeTomTomClient; a real client "
            "was created instead, risking real API calls."
        )


    def test_no_real_api_calls_during_tests(self, client, monkeypatch):
        """Verify the fake remains active and the API key is restored."""
        import os

        import backend.api as api_mod
        from backend.test.conftest import FakeTomTomClient

        key_name = "TOMTOM_API_KEY"
        had_original_key = key_name in os.environ
        original_key = os.environ.get(key_name)
        try:
            with monkeypatch.context() as scoped_monkeypatch:
                scoped_monkeypatch.setenv(key_name, "fake_key_for_testing")
                assert os.environ[key_name] == "fake_key_for_testing"
                assert isinstance(api_mod._tomtom_client, FakeTomTomClient), (
                    "A real TomTom client is active despite the test API key."
                )
        finally:
            if had_original_key:
                assert os.environ.get(key_name) == original_key
            else:
                assert key_name not in os.environ


# ═══════════════════════════════════════════════════════════════
# 8. Vehicle Energy API Integration Tests
# ═══════════════════════════════════════════════════════════════
class TestVehicleEnergyAPI:
    """Vehicle-energy API integration tests covering all validation scenarios."""

    def test_01_valid_petrol_vehicle_request(self, client):
        """Valid petrol vehicle request returns HTTP 200 and correct energy fields."""
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "petrol",
                "efficiency": 12.0,
                "energy_price": 97.0,
                "battery_capacity_kwh": None,
            }
        })
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "success"

        # Check energy fields exist in route_options
        route_option = data["route_options"][0]
        energy_fields = ["energy_consumption", "energy_unit", "efficiency",
                        "efficiency_unit", "energy_price_inr", "energy_cost_inr",
                        "battery_percent_consumed"]
        for field in energy_fields:
            assert field in route_option, f"Missing energy field: {field}"

        # Verify petrol-specific values
        assert route_option["energy_unit"] == "L"
        assert route_option["efficiency_unit"] == "km/L"
        assert route_option["battery_percent_consumed"] is None
        assert route_option["energy_price_inr"] == 97.0
        assert route_option["energy_cost_inr"] > 0

    def test_02_valid_diesel_vehicle_request(self, client):
        """Valid diesel vehicle request returns HTTP 200 and correct energy fields."""
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "diesel",
                "efficiency": 10.0,
                "energy_price": 90.0,
                "battery_capacity_kwh": None,
            }
        })
        assert resp.status_code == 200
        data = resp.json()
        route_option = data["route_options"][0]

        assert route_option["energy_unit"] == "L"
        assert route_option["efficiency_unit"] == "km/L"
        assert route_option["energy_price_inr"] == 90.0
        assert route_option["battery_percent_consumed"] is None

    def test_03_valid_cng_vehicle_request(self, client):
        """Valid CNG vehicle request returns HTTP 200 and correct energy fields."""
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "cng",
                "efficiency": 4.4,
                "energy_price": 75.0,
                "battery_capacity_kwh": None,
            }
        })
        assert resp.status_code == 200
        data = resp.json()
        route_option = data["route_options"][0]

        assert route_option["energy_unit"] == "kg"
        assert route_option["efficiency_unit"] == "km/kg"
        assert route_option["energy_price_inr"] == 75.0
        assert route_option["battery_percent_consumed"] is None

    def test_04_valid_electric_vehicle_request(self, client):
        """Valid electric vehicle request returns HTTP 200 and correct energy fields, including battery percentage."""
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "electric",
                "efficiency": 4.2,
                "energy_price": 10.0,
                "battery_capacity_kwh": 40.0,
            }
        })
        assert resp.status_code == 200
        data = resp.json()
        route_option = data["route_options"][0]

        assert route_option["energy_unit"] == "kWh"
        assert route_option["efficiency_unit"] == "kWh/100km"
        assert route_option["energy_price_inr"] == 10.0
        assert route_option["battery_percent_consumed"] is not None
        assert route_option["battery_percent_consumed"] >= 0

    def test_integer_and_float_numeric_values_are_accepted(self):
        from backend.api import RouteRequest

        request = RouteRequest(
            origin_lat=28,
            origin_lon=77.209,
            dest_lat=28.628,
            dest_lon=77.2195,
            departure_datetime=REPLAY_DT,
            vehicle={
                "category": "car",
                "energy_type": "electric",
                "efficiency": 4,
                "energy_price": 10.5,
                "battery_capacity_kwh": 40,
            },
        )
        assert request.origin_lat == 28.0
        assert request.vehicle.efficiency == 4.0
        assert request.vehicle.energy_price == 10.5
        assert request.vehicle.battery_capacity_kwh == 40.0

    @pytest.mark.parametrize("field", ["efficiency", "energy_price"])
    @pytest.mark.parametrize("value", [True, False])
    def test_boolean_vehicle_numeric_inputs_return_422(self, client, field, value):
        vehicle = {
            "category": "car",
            "energy_type": "petrol",
            "efficiency": 12.0,
            "energy_price": 97.0,
        }
        vehicle[field] = value
        resp = client.post("/route", json={**_base_payload(), "vehicle": vehicle})
        assert resp.status_code == 422
        assert "detail" in resp.json()

    @pytest.mark.parametrize("energy_type", ["petrol", "diesel", "cng"])
    def test_non_electric_vehicle_without_battery_remains_valid(self, energy_type):
        from backend.api import Vehicle

        efficiency = {"petrol": 12.0, "diesel": 10.0, "cng": 4.4}[energy_type]
        vehicle = Vehicle(
            category="car",
            energy_type=energy_type,
            efficiency=efficiency,
            energy_price=90.0,
        )
        assert vehicle.battery_capacity_kwh is None

    def test_05_request_without_vehicle_uses_backend_defaults(self, client):
        """A normal route request uses the configured Car + Petrol estimate."""
        response = client.post("/route", json=_base_payload())
        assert response.status_code == 200
        data = response.json()
        route_option = data["route_options"][0]

        assert data["energy_profile"]["travel_mode"] == "car"
        assert data["energy_profile"]["vehicle_category"] == "car"
        assert data["energy_profile"]["energy_type"] == "petrol"
        assert data["energy_profile"]["estimate_available"] is True
        assert route_option["efficiency"] == 15.0
        assert route_option["efficiency_unit"] == "km/L"
        assert route_option["energy_price_inr"] == 95.0
        assert route_option["energy_price_unit"] == "INR/L"
        assert route_option["price_is_live"] is False
        assert route_option["energy_distance_basis"] == "graph_routed_distance_km"
        assert "energy_estimates" in route_option

    def test_all_supported_energy_profiles_are_returned_for_each_route_option(self, client):
        response = client.post("/route", json=_base_payload(
            travel_mode="motorcycle", energy_type="electric",
        ))
        assert response.status_code == 200
        data = response.json()
        assert data["energy_profile"]["travel_mode"] == "motorcycle"
        assert data["energy_profile"]["vehicle_category"] == "motorcycle"
        assert data["energy_profile"]["energy_type"] == "electric"
        assert data["energy_profile"]["estimate_available"] is True

        expected_profiles = {
            ("car", "petrol"): (15.0, "km/L", 95.0, "INR/L", "L"),
            ("car", "diesel"): (18.0, "km/L", 88.0, "INR/L", "L"),
            ("car", "electric"): (15.0, "kWh/100km", 8.0, "INR/kWh", "kWh"),
            ("motorcycle", "petrol"): (40.0, "km/L", 95.0, "INR/L", "L"),
            ("motorcycle", "electric"): (4.0, "kWh/100km", 8.0, "INR/kWh", "kWh"),
        }
        for option in data["route_options"]:
            distance_km = option["graph_routed_distance_km"]
            for (category, energy_type), values in expected_profiles.items():
                efficiency, efficiency_unit, price, price_unit, energy_unit = values
                estimate = option["energy_estimates"][category][energy_type]
                consumption = (
                    distance_km * efficiency / 100
                    if energy_type == "electric"
                    else distance_km / efficiency
                )
                assert estimate["efficiency"] == efficiency
                assert estimate["efficiency_unit"] == efficiency_unit
                assert estimate["energy_price_inr"] == price
                assert estimate["price_unit"] == price_unit
                assert estimate["energy_price_unit"] == price_unit
                assert estimate["currency"] == "INR"
                assert estimate["reference_location"] == "Delhi, India"
                assert estimate["price_is_live"] is False
                assert estimate["is_approximate"] is True
                assert estimate["energy_unit"] == energy_unit
                assert estimate["energy_consumption"] == pytest.approx(consumption)
                assert estimate["energy_cost_inr"] == pytest.approx(consumption * price)
                assert estimate["energy_distance_basis"] == "graph_routed_distance_km"

        primary = data["route_options"][0]["energy_estimates"]["motorcycle"]["electric"]
        for key in (
            "energy_consumption", "energy_unit", "efficiency", "efficiency_unit",
            "energy_price_inr", "energy_price_unit", "energy_cost_inr",
            "reference_location", "estimate_basis",
        ):
            assert data[key] == primary[key]

    @pytest.mark.parametrize("travel_mode", ["bus", "bicycle", "walking"])
    def test_unsupported_travel_modes_have_no_active_energy_estimate(self, client, travel_mode):
        response = client.post("/route", json=_base_payload(
            travel_mode=travel_mode, energy_type="electric",
        ))
        assert response.status_code == 200
        data = response.json()
        assert data["energy_profile"]["estimate_available"] is False
        assert data["energy_profile"]["assumptions"] is None
        assert data["energy_profile"]["unavailable_reason"] == "unsupported_travel_mode"
        assert "energy_consumption" not in data
        assert all("energy_consumption" not in option for option in data["route_options"])

    def test_06_invalid_category_returns_422(self, client):
        """Invalid category returns HTTP 422."""
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "invalid_category",
                "energy_type": "petrol",
                "efficiency": 12.0,
                "energy_price": 97.0,
            }
        })
        assert resp.status_code == 422
        # API returns error details in 'detail' field
        response_data = resp.json()
        assert "detail" in response_data

    def test_07_invalid_energy_type_returns_422(self, client):
        """Invalid energy_type returns HTTP 422."""
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "invalid_energy_type",
                "efficiency": 12.0,
                "energy_price": 97.0,
            }
        })
        assert resp.status_code == 422
        response_data = resp.json()
        assert "detail" in response_data

    def test_08_zero_or_negative_efficiency_returns_422(self, client):
        """Zero or negative efficiency returns HTTP 422."""
        for efficiency in [0.0, -1.0, -100.0]:
            resp = client.post("/route", json={
                **_base_payload(),
                "vehicle": {
                    "category": "car",
                    "energy_type": "petrol",
                    "efficiency": efficiency,
                    "energy_price": 97.0,
                }
            })
            assert resp.status_code == 422, f"Expected 422 for efficiency {efficiency}"
            response_data = resp.json()
            assert "detail" in response_data

    def test_09_negative_energy_price_returns_422(self, client):
        """Negative energy_price returns HTTP 422."""
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "petrol",
                "efficiency": 12.0,
                "energy_price": -5.0,
            }
        })
        assert resp.status_code == 422
        response_data = resp.json()
        assert "detail" in response_data

    @pytest.mark.parametrize(
        ("field", "vehicle_json"),
        [
            (
                "efficiency",
                '"category":"car","energy_type":"petrol",'
                '"efficiency":NaN,"energy_price":97.0',
            ),
            (
                "efficiency",
                '"category":"car","energy_type":"petrol",'
                '"efficiency":Infinity,"energy_price":97.0',
            ),
            (
                "efficiency",
                '"category":"car","energy_type":"petrol",'
                '"efficiency":-Infinity,"energy_price":97.0',
            ),
            (
                "energy_price",
                '"category":"car","energy_type":"petrol",'
                '"efficiency":12.0,"energy_price":NaN',
            ),
            (
                "energy_price",
                '"category":"car","energy_type":"petrol",'
                '"efficiency":12.0,"energy_price":Infinity',
            ),
            (
                "battery_capacity_kwh",
                '"category":"car","energy_type":"electric",'
                '"efficiency":4.2,"energy_price":10.0,'
                '"battery_capacity_kwh":NaN',
            ),
            (
                "battery_capacity_kwh",
                '"category":"car","energy_type":"electric",'
                '"efficiency":4.2,"energy_price":10.0,'
                '"battery_capacity_kwh":Infinity',
            ),
        ],
    )
    def test_10_non_finite_numeric_inputs_return_422(self, client, field, vehicle_json):
        """Raw NaN/Infinity JSON values are rejected by vehicle validation."""
        request_body = (
            json.dumps(_base_payload(), separators=(",", ":"))[:-1]
            + ',"vehicle":{'
            + vehicle_json
            + "}}"
        )
        resp = client.post(
            "/route",
            content=request_body,
            headers={"content-type": "application/json"},
        )

        assert resp.status_code == 422, f"Expected 422 for non-finite {field}"
        errors = resp.json()["detail"]
        assert isinstance(errors, list)
        assert all({"type", "loc", "msg"}.issubset(error) for error in errors)
        assert all("input" not in error for error in errors)
        assert any(error.get("loc", [])[-1:] == [field] for error in errors), (
            f"Expected validation error for {field}, got: {errors}"
        )

    def test_11_battery_capacity_kwh_supplied_for_non_electric_vehicle_returns_422(self, client):
        """battery_capacity_kwh supplied for a non-electric vehicle returns HTTP 422."""
        for energy_type in ["petrol", "diesel", "cng"]:
            resp = client.post("/route", json={
                **_base_payload(),
                "vehicle": {
                    "category": "car",
                    "energy_type": energy_type,
                    "efficiency": 12.0 if energy_type == "petrol" else (10.0 if energy_type == "diesel" else 4.4),
                    "energy_price": 97.0,
                    "battery_capacity_kwh": 50.0,
                }
            })
            assert resp.status_code == 422, f"Expected 422 for {energy_type} with battery capacity"
            response_data = resp.json()
            assert "detail" in response_data

    @pytest.mark.parametrize("include_battery_capacity", [False, True])
    def test_12_ev_requires_battery_capacity(self, client, include_battery_capacity):
        vehicle = {
            "category": "car",
            "energy_type": "electric",
            "efficiency": 4.2,
            "energy_price": 10.0,
        }
        if include_battery_capacity:
            vehicle["battery_capacity_kwh"] = None

        resp = client.post("/route", json={**_base_payload(), "vehicle": vehicle})
        assert resp.status_code == 422
        assert "detail" in resp.json()

    @pytest.mark.parametrize("capacity", [0, -1])
    def test_ev_zero_or_negative_battery_capacity_returns_422(self, client, capacity):
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "electric",
                "efficiency": 4.2,
                "energy_price": 10.0,
                "battery_capacity_kwh": capacity,
            },
        })
        assert resp.status_code == 422

    @pytest.mark.parametrize("capacity", [True, False])
    def test_ev_boolean_battery_capacity_returns_422(self, client, capacity):
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "electric",
                "efficiency": 4.2,
                "energy_price": 10.0,
                "battery_capacity_kwh": capacity,
            },
        })
        assert resp.status_code == 422

    def test_13_every_route_options_entry_has_energy_calculated_using_that_specific_option_s_distance(self, client):
        """Every route_options[] entry has energy calculated using that specific option's total_distance_km."""
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "petrol",
                "efficiency": 12.0,
                "energy_price": 97.0,
            }
        })
        assert resp.status_code == 200
        data = resp.json()

        # Test with different distances by using different route options
        # We'll check that each option has energy calculated based on its own distance
        route_options = data["route_options"]
        for i, option in enumerate(route_options):
            # For petrol with efficiency 12.0 km/L, energy = distance_km / 12.0
            expected_consumption = option["distance_km"] / 12.0
            assert option["energy_consumption"] == pytest.approx(expected_consumption)
            assert option["energy_cost_inr"] == pytest.approx(expected_consumption * 97.0)
            assert option["energy_unit"] == "L"

    def test_14_top_level_energy_fields_exact_match_primary_route_option(self, client):
        """Top-level energy fields exactly match the primary route option."""
        resp = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "diesel",
                "efficiency": 10.0,
                "energy_price": 90.0,
            }
        })
        assert resp.status_code == 200
        data = resp.json()
        primary_option = data["route_options"][0]

        # Check that top-level energy fields match primary option
        for field in ["energy_consumption", "energy_unit", "efficiency",
                     "efficiency_unit", "energy_price_inr", "energy_cost_inr",
                     "battery_percent_consumed"]:
            assert field in data, f"Missing top-level energy field: {field}"
            assert data[field] == primary_option[field], \
                f"Top-level {field} doesn't match primary option {field}"

    def test_15_eta_remains_identical_with_and_without_vehicle_information(self, client):
        """ETA remains identical with and without vehicle information."""
        # Get route without vehicle
        resp_no_vehicle = client.post("/route", json=_base_payload())
        assert resp_no_vehicle.status_code == 200
        data_no_vehicle = resp_no_vehicle.json()

        # Get route with petrol vehicle
        resp_with_vehicle = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "petrol",
                "efficiency": 12.0,
                "energy_price": 97.0,
            }
        })
        assert resp_with_vehicle.status_code == 200
        data_with_vehicle = resp_with_vehicle.json()

        # Compare ETA (both in minutes and seconds for thoroughness)
        assert data_no_vehicle["eta_minutes"] == data_with_vehicle["eta_minutes"], \
            f"ETA minutes differ: {data_no_vehicle['eta_minutes']} vs {data_with_vehicle['eta_minutes']}"
        assert data_no_vehicle["eta_minutes"] == pytest.approx(data_with_vehicle["eta_minutes"], rel=1e-10)

    def test_16_route_objectives_and_optimization_costs_unchanged_with_and_without_vehicle_information(self, client):
        """Route objectives and optimization costs remain unchanged with and without vehicle information."""
        # Get route without vehicle
        resp_no_vehicle = client.post("/route", json=_base_payload())
        assert resp_no_vehicle.status_code == 200
        data_no_vehicle = resp_no_vehicle.json()

        # Get route with electric vehicle
        resp_with_vehicle = client.post("/route", json={
            **_base_payload(),
            "vehicle": {
                "category": "car",
                "energy_type": "electric",
                "efficiency": 4.2,
                "energy_price": 10.0,
                "battery_capacity_kwh": 40.0,
            }
        })
        assert resp_with_vehicle.status_code == 200
        data_with_vehicle = resp_with_vehicle.json()

        # Compare route objectives and optimization costs for each option
        route_options_no_vehicle = data_no_vehicle["route_options"]
        route_options_with_vehicle = data_with_vehicle["route_options"]

        assert len(route_options_no_vehicle) == len(route_options_with_vehicle), \
            "Number of route options changed"

        for no_vehicle_option, with_vehicle_option in zip(route_options_no_vehicle, route_options_with_vehicle):
            # Check objectives and optimization costs are identical
            assert no_vehicle_option["objective"] == with_vehicle_option["objective"], \
                "Route objective changed"
            assert no_vehicle_option["optimization_cost"] == with_vehicle_option["optimization_cost"], \
                "Optimization cost changed"
            assert no_vehicle_option["optimization_cost_unit"] == with_vehicle_option["optimization_cost_unit"], \
                "Optimization cost unit changed"

            # Note: distance, eta, and other metrics may differ slightly due to vehicle-specific calculations
            # but objectives and costs should be identical

class TestFrontendEntrySelection:
    def test_react_build_entry_is_preferred_without_replacing_legacy_entry(self, tmp_path, monkeypatch):
        from backend import api as api_mod

        legacy = tmp_path / "index.html"
        react = tmp_path / "react-index.html"
        legacy.write_text("legacy", encoding="utf-8")
        react.write_text("react", encoding="utf-8")
        monkeypatch.setattr(api_mod, "_FRONTEND_DIR", tmp_path)

        response = api_mod.serve_index()

        assert Path(response.path) == react
        assert legacy.read_text(encoding="utf-8") == "legacy"

    def test_legacy_entry_is_fallback_before_a_react_build(self, tmp_path, monkeypatch):
        from backend import api as api_mod

        legacy = tmp_path / "index.html"
        legacy.write_text("legacy", encoding="utf-8")
        monkeypatch.setattr(api_mod, "_FRONTEND_DIR", tmp_path)

        response = api_mod.serve_index()

        assert Path(response.path) == legacy
