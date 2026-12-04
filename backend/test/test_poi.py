"""Focused tests for Geoapify nearby POI discovery (no live requests)."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend.poi import (
    CATEGORY_MAPPING,
    MAX_LIMIT,
    GeoapifyNotConfiguredError,
    GeoapifyPlacesProvider,
    GeoapifyProviderError,
    GeoapifyTimeoutError,
)

DELHI_FEATURE = {
    "type": "Feature",
    "geometry": {"type": "Point", "coordinates": [77.2167, 28.6315]},
    "properties": {
        "place_id": "stable-place-id",
        "name": "Connaught Place",
        "lat": 28.6315,
        "lon": 77.2167,
        "formatted": "Connaught Place, New Delhi, India",
        "categories": ["commercial.shopping_mall"],
        "contact": {"phone": "+91 11 0000 0000", "website": "https://example.test"},
        "opening_hours": "Mo-Su 10:00-22:00",
    },
}


def _provider(api_key="test-secret"):
    return GeoapifyPlacesProvider(api_key=api_key, timeout=0.1)


def test_response_parsing_keeps_named_places_and_provider_metadata():
    results = GeoapifyPlacesProvider._parse_response({"features": [DELHI_FEATURE]}, "shops")
    assert len(results) == 1
    place = results[0]
    assert place.id == "stable-place-id"
    assert place.name == "Connaught Place"
    assert (place.latitude, place.longitude) == pytest.approx((28.6315, 77.2167))
    assert place.display_name == "Connaught Place, New Delhi, India"
    assert place.category_label == "Shops"
    assert place.phone == "+91 11 0000 0000"
    assert place.website == "https://example.test"
    assert place.opening_hours == "Mo-Su 10:00-22:00"


def test_invalid_or_missing_coordinates_and_names_are_dropped():
    features = [
        {"properties": {"name": "No geometry"}},
        {"geometry": {"coordinates": [float("nan"), 28]}, "properties": {"name": "NaN"}},
        {"geometry": {"coordinates": [181, 28]}, "properties": {"name": "Out of range"}},
        {"geometry": {"coordinates": [77, 28]}, "properties": {"name": "   "}},
        {"geometry": {"coordinates": [77, True]}, "properties": {"name": "Boolean"}},
    ]
    assert GeoapifyPlacesProvider._parse_response({"features": features}, "shops") == []


def test_coordinate_properties_fall_back_to_geojson_point():
    feature = {"geometry": {"coordinates": [77.2, 28.6]}, "properties": {"name": "Fallback"}}
    place = GeoapifyPlacesProvider._parse_response({"features": [feature]}, "parking")[0]
    assert place.latitude == pytest.approx(28.6)
    assert place.longitude == pytest.approx(77.2)
    assert place.id.startswith("geoapify:")


def test_parser_deduplicates_stable_ids_and_caps_results():
    duplicate = {**DELHI_FEATURE, "properties": {**DELHI_FEATURE["properties"], "name": "Duplicate"}}
    features = [DELHI_FEATURE, duplicate]
    features.extend({"geometry": {"coordinates": [77 + i / 10000, 28.6]}, "properties": {"place_id": str(i), "name": f"Place {i}"}} for i in range(20))
    places = GeoapifyPlacesProvider._parse_response({"features": features}, "markets", 3)
    assert len(places) == 3
    assert places[0].name == "Connaught Place"
    assert places[0].category_label == "Markets"


def test_optional_metadata_is_absent_unless_provider_returns_it():
    feature = {"geometry": {"coordinates": [77.2, 28.6]}, "properties": {"name": "Plain place", "website": "javascript:alert(1)"}}
    place = GeoapifyPlacesProvider._parse_response({"features": [feature]}, "hospitals")[0]
    assert place.phone is None
    assert place.website is None
    assert place.opening_hours is None


def test_uses_category_mapping_and_clamps_limit():
    provider = _provider()
    response = MagicMock()
    response.content = b"{}"
    response.json.return_value = {"features": []}
    response.raise_for_status = MagicMock()
    with patch.object(provider._client, "get", return_value=response) as get:
        assert provider.search("markets", west=77.1, south=28.5, east=77.3, north=28.7, limit=1000) == []
    params = get.call_args.kwargs["params"]
    assert params["categories"] == ",".join(CATEGORY_MAPPING["markets"])
    assert params["filter"] == "rect:77.1,28.5,77.3,28.7"
    assert params["limit"] == MAX_LIMIT
    assert params["apiKey"] == "test-secret"


@pytest.mark.parametrize("bounds", [
    {"west": 77.3, "south": 28.5, "east": 77.1, "north": 28.7},
    {"west": 77.1, "south": 28.7, "east": 77.3, "north": 28.5},
    {"west": float("nan"), "south": 28.5, "east": 77.3, "north": 28.7},
    {"west": 77.1, "south": 28.5, "east": 78.2, "north": 28.7},
])
def test_invalid_bounding_boxes_are_rejected(bounds):
    with pytest.raises(ValueError):
        _provider().search("shops", **bounds)


def test_missing_api_key_is_reported_without_network_access(monkeypatch):
    monkeypatch.delenv("GEOAPIFY_API_KEY", raising=False)
    provider = GeoapifyPlacesProvider()
    assert not provider.available
    with pytest.raises(GeoapifyNotConfiguredError):
        provider.search("shops", west=77.1, south=28.5, east=77.3, north=28.7)


def test_timeout_and_provider_errors_are_safe():
    provider = _provider()
    with patch.object(provider._client, "get", side_effect=httpx.TimeoutException("secret URL")):
        with pytest.raises(GeoapifyTimeoutError, match="timed out"):
            provider.search("shops", west=77.1, south=28.5, east=77.3, north=28.7)
    response = MagicMock()
    response.status_code = 503
    response.raise_for_status.side_effect = httpx.HTTPStatusError("secret URL", request=MagicMock(), response=response)
    with patch.object(provider._client, "get", return_value=response):
        with pytest.raises(GeoapifyProviderError, match="provider returned an error"):
            provider.search("hospitals", west=77.1, south=28.5, east=77.3, north=28.7)


def test_successful_empty_result_is_cached():
    provider = _provider()
    response = MagicMock()
    response.content = b"{}"
    response.json.return_value = {"features": []}
    response.raise_for_status = MagicMock()
    with patch.object(provider._client, "get", return_value=response) as get:
        first = provider.search("parking", west=77.1, south=28.5, east=77.3, north=28.7)
        second = provider.search("parking", west=77.1, south=28.5, east=77.3, north=28.7)
    assert first == second == []
    get.assert_called_once()


def test_malformed_feature_collection_is_reported_as_provider_error():
    provider = _provider()
    response = MagicMock()
    response.content = b'{"error":"invalid response"}'
    response.json.return_value = {"error": "invalid response"}
    response.raise_for_status = MagicMock()
    with patch.object(provider._client, "get", return_value=response):
        with pytest.raises(GeoapifyProviderError, match="invalid data"):
            provider.search("shops", west=77.1, south=28.5, east=77.3, north=28.7)


@pytest.mark.parametrize("category,expected", [
    ("shops", "commercial"),
    ("hospitals", "healthcare.hospital"),
    ("markets", "commercial.supermarket,commercial.marketplace"),
    ("parking", "parking"),
])
def test_each_category_uses_its_geoapify_mapping(category, expected):
    provider = _provider()
    response = MagicMock()
    response.content = b"{}"
    response.json.return_value = {"features": []}
    response.raise_for_status = MagicMock()
    with patch.object(provider._client, "get", return_value=response) as get:
        provider.search(category, west=77.1, south=28.5, east=77.3, north=28.7)
    assert get.call_args.kwargs["params"]["categories"] == expected


def test_provider_response_size_is_bounded():
    provider = _provider()
    response = MagicMock()
    response.content = b"x" * (1_000_001)
    response.raise_for_status = MagicMock()
    with patch.object(provider._client, "get", return_value=response):
        with pytest.raises(GeoapifyProviderError, match="size limit"):
            provider.search("shops", west=77.1, south=28.5, east=77.3, north=28.7)


def test_concurrent_identical_requests_are_deduplicated():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    provider = _provider()
    response = MagicMock()
    response.content = b"{}"
    response.json.return_value = {"features": []}
    response.raise_for_status = MagicMock()
    started = Event()
    release = Event()

    def delayed_get(*args, **kwargs):
        started.set()
        assert release.wait(2)
        return response

    with patch.object(provider._client, "get", side_effect=delayed_get) as get:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(provider.search, "shops", west=77.1, south=28.5, east=77.3, north=28.7)
            assert started.wait(1)
            second = pool.submit(provider.search, "shops", west=77.1, south=28.5, east=77.3, north=28.7)
            release.set()
            assert first.result(timeout=2) == []
            assert second.result(timeout=2) == []
    get.assert_called_once()


class TestNearbyEndpoint:
    def setup_method(self):
        from backend.api import app
        self.client = TestClient(app, raise_server_exceptions=False)

    def test_invalid_viewport_and_category_are_rejected(self):
        assert self.client.get("/api/nearby", params={"category": "shops"}).status_code == 422
        response = self.client.get("/api/nearby", params={"category": "unknown", "west": 77, "south": 28, "east": 77.1, "north": 28.1})
        assert response.status_code == 422

    def test_missing_key_returns_clear_configuration_status(self):
        from backend import api as api_mod
        original = api_mod._poi_provider
        api_mod._poi_provider = GeoapifyPlacesProvider(api_key="")
        try:
            response = self.client.get("/api/nearby", params={"category": "shops", "west": 77.1, "south": 28.5, "east": 77.3, "north": 28.7})
            assert response.status_code == 503
            assert "not configured" in response.json()["detail"].lower()
        finally:
            api_mod._poi_provider = original

    def test_success_returns_bounded_geoapify_contract(self):
        from backend import api as api_mod
        from backend.poi import NearbyPlace
        original = api_mod._poi_provider
        fake = MagicMock()
        fake.search.return_value = [NearbyPlace(
            id="id-1", name="Market", latitude=28.6, longitude=77.2,
            category="markets", category_label="Markets", display_name="Delhi",
        )]
        api_mod._poi_provider = fake
        try:
            response = self.client.get("/api/nearby", params={"category": "markets", "west": 77.1, "south": 28.5, "east": 77.3, "north": 28.7})
            assert response.status_code == 200
            body = response.json()
            assert body["count"] == 1
            assert body["results"][0]["id"] == "id-1"
            assert body["results"][0]["phone"] is None
            fake.search.assert_called_once()
        finally:
            api_mod._poi_provider = original

    def test_provider_timeout_maps_to_gateway_timeout(self):
        from backend import api as api_mod
        original = api_mod._poi_provider
        fake = MagicMock()
        fake.search.side_effect = GeoapifyTimeoutError("Nearby places request timed out.")
        api_mod._poi_provider = fake
        try:
            response = self.client.get("/api/nearby", params={"category": "shops", "west": 77.1, "south": 28.5, "east": 77.3, "north": 28.7})
            assert response.status_code == 504
        finally:
            api_mod._poi_provider = original
