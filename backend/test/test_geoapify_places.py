"""Focused tests for the Geoapify Places adapter and POI endpoint."""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend.geoapify_places import (
    GEOAPIFY_CATEGORY_MAPPING,
    GeoapifyPlaceResult,
    GeoapifyPlacesError,
    GeoapifyPlacesProvider,
    parse_geoapify_bbox,
    parse_geoapify_route_geometry,
)

SECRET_KEY = "test-only-geoapify-secret"


def _feature(
    *,
    place_id="central-market-1",
    name: str | None = "Central Market",
    coordinates=(77.21, 28.62),
    categories=("commercial.marketplace",),
    geometry_type="Point",
):
    return {
        "type": "Feature",
        "geometry": {"type": geometry_type, "coordinates": list(coordinates) if coordinates is not None else None},
        "properties": {
            "place_id": place_id,
            "name": name,
            "categories": list(categories) if categories is not None else None,
            "formatted": "Central Delhi, India",
        },
    }


def _provider(status=200, payload=None, *, api_key=SECRET_KEY, body=None):
    requests = []

    def handler(request):
        requests.append(request)
        if payload is not None:
            return httpx.Response(status, json=payload)
        return httpx.Response(status, text=body or "")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GeoapifyPlacesProvider(api_key, client=client)
    return provider, client, requests


def _run(coroutine):
    return asyncio.run(coroutine)


def test_category_mapping_uses_supported_specific_geoapify_categories():
    assert GEOAPIFY_CATEGORY_MAPPING["hospitals"] == ("healthcare.hospital",)
    assert GEOAPIFY_CATEGORY_MAPPING["markets"] == ("commercial.marketplace",)
    assert GEOAPIFY_CATEGORY_MAPPING["parking"] == ("parking.cars",)
    assert "commercial.supermarket" in GEOAPIFY_CATEGORY_MAPPING["shops"]
    assert "commercial" not in GEOAPIFY_CATEGORY_MAPPING["shops"]
    assert "healthcare" not in GEOAPIFY_CATEGORY_MAPPING["hospitals"]


@pytest.mark.parametrize("ui_category", ["shops", "hospitals", "markets", "parking"])
def test_each_ui_category_uses_one_geoapify_api_call(ui_category):
    provider, client, requests = _provider(payload={"features": []})

    async def call():
        return await provider.search(
            (ui_category,), bbox=(77.20, 28.62, 77.22, 28.64)
        )

    try:
        assert _run(call()) == []
        assert len(requests) == 1
        requested_categories = set(requests[0].url.params["categories"].split(","))
        assert requested_categories == set(GEOAPIFY_CATEGORY_MAPPING[ui_category])
    finally:
        _run(client.aclose())


def test_bbox_parser_uses_longitude_latitude_longitude_latitude_order():
    assert parse_geoapify_bbox("77.20,28.62,77.22,28.64") == (
        77.20,
        28.62,
        77.22,
        28.64,
    )
    with pytest.raises(ValueError, match="bbox"):
        parse_geoapify_bbox("77.22,28.62,77.20,28.64")


def test_route_geometry_parser_validates_geojson_coordinate_order_and_bounds():
    geometry = {
        "type": "LineString",
        "coordinates": [[77.20, 28.62], [77.22, 28.64]],
    }
    assert parse_geoapify_route_geometry(geometry) == geometry

    for invalid in (
        {"type": "Polygon", "coordinates": geometry["coordinates"]},
        {"type": "LineString", "coordinates": [[77.2, 28.62]]},
        {"type": "LineString", "coordinates": [[181, 28.62], [77.2, 28.63]]},
        {"type": "LineString", "coordinates": [[77.2, True], [77.2, 28.63]]},
        {"type": "LineString", "coordinates": [[77.2, float("nan")], [77.2, 28.63]]},
    ):
        with pytest.raises(ValueError, match="route_geometry"):
            parse_geoapify_route_geometry(invalid)


def test_route_search_uses_geoapify_polyline_filter_without_putting_key_in_url():
    provider, client, requests = _provider(payload={"features": [_feature()]})
    route_geometry = {
        "type": "LineString",
        "coordinates": [[77.20, 28.62], [77.22, 28.64]],
    }

    async def call():
        return await provider.search_along_route(
            ("markets", "hospitals"),
            route_geometry=route_geometry,
            corridor_meters=500,
            limit=24,
            request_id="route-poi-17",
        )

    try:
        results = _run(call())
        request = requests[0]
        body = request.read()
        import json

        payload = json.loads(body)
        assert request.method == "POST"
        assert request.url.path == "/v2/places"
        assert request.url.params["limit"] == "24"
        assert "apiKey" not in request.url.params
        assert request.headers["x-api-key"] == SECRET_KEY
        assert payload["categories"] == ["commercial.marketplace", "healthcare.hospital"]
        assert payload["filter"] == {
            "type": "polyline",
            "geometry": route_geometry,
            "buffer": 500.0,
        }
        assert [place.geoapify_place_id for place in results] == ["central-market-1"]
    finally:
        _run(client.aclose())


def test_request_uses_geoapify_get_parameters_and_configured_result_limit():
    provider, client, requests = _provider(payload={"features": []})

    async def call():
        return await provider.search(
            ("markets",), bbox=(77.20, 28.62, 77.22, 28.64), limit=300
        )

    try:
        assert _run(call()) == []
        request = requests[0]
        assert request.method == "GET"
        assert request.url.params["categories"] == "commercial.marketplace"
        assert request.url.params["filter"] == "rect:77.2,28.62,77.22,28.64"
        assert request.url.params["lang"] == "en"
        assert request.url.params["limit"] == "150"
        assert len(requests) == 1
        assert request.url.params.get("apiKey") is None
        assert request.headers["x-api-key"] == SECRET_KEY
    finally:
        _run(client.aclose())


def test_logs_geoapify_status_count_wait_and_parsing_without_credentials(caplog):
    provider, client, requests = _provider(payload={"features": [_feature()]})

    async def call():
        return await provider.search(
            ("markets",),
            bbox="77.20,28.62,77.22,28.64",
            request_id="poi-17",
        )

    try:
        with caplog.at_level(logging.INFO, logger="backend.geoapify_places"):
            assert len(_run(call())) == 1
        assert len(requests) == 1
        assert "'request_id': 'poi-17'" in caplog.text
        assert "'geoapify_api_calls_per_search': 1" in caplog.text
        assert "'status': 200" in caplog.text
        assert "'feature_count': 1" in caplog.text
        assert "'normalized_feature_count': 1" in caplog.text
        assert "'provider_wait_ms':" in caplog.text
        assert "'json_parse_ms':" in caplog.text
        assert "'normalization_ms':" in caplog.text
        assert SECRET_KEY not in caplog.text
    finally:
        _run(client.aclose())


def test_normalizes_successful_geojson_with_place_details_and_contract_fields():
    provider, client, _ = _provider(payload={"type": "FeatureCollection", "features": [_feature()]})

    async def call():
        return await provider.search(("markets",), bbox="77.20,28.62,77.22,28.64")

    try:
        places = _run(call())
        assert len(places) == 1
        result = places[0].as_api_result()
        assert result["id"] == "geoapify-central-market-1"
        assert result["name"] == "Central Market"
        assert result["category"] == "markets"
        assert result["latitude"] == pytest.approx(28.62)
        assert result["longitude"] == pytest.approx(77.21)
        assert result["position"] == [28.62, 77.21]
        assert result["address"] == "Central Delhi, India"
        assert result["photoUrl"] is None
        assert result["source"] == "geoapify"
        assert result["geoapifyPlaceId"] == "central-market-1"
        assert result["geoapifyCategory"] == "commercial.marketplace"
    finally:
        _run(client.aclose())


def test_skips_invalid_or_missing_geometry_and_coordinates():
    payload = {
        "features": [
            _feature(),
            _feature(place_id="missing", coordinates=None),
            _feature(place_id="short", coordinates=(77.2,)),
            _feature(place_id="out-of-range", coordinates=(181, 28.62)),
            _feature(place_id="oversized-coordinate", coordinates=(10**1000, 28.62)),
            _feature(place_id="non-point", geometry_type="Polygon"),
        ]
    }
    provider, client, _ = _provider(payload=payload)

    async def call():
        return await provider.search(("markets",), bbox="77.20,28.62,77.22,28.64")

    try:
        assert [place.geoapify_place_id for place in _run(call())] == ["central-market-1"]
    finally:
        _run(client.aclose())


@pytest.mark.parametrize("payload", [None, {}, {"features": {}}])
def test_rejects_malformed_feature_collections(payload):
    provider, client, _ = _provider(payload=payload)

    async def call():
        await provider.search(("markets",), bbox="77.20,28.62,77.22,28.64")

    try:
        with pytest.raises(GeoapifyPlacesError) as raised:
            _run(call())
        assert raised.value.code == "INVALID_RESPONSE"
    finally:
        _run(client.aclose())


def test_skips_features_with_missing_or_blank_names():
    provider, client, _ = _provider(payload={
        "features": [
            _feature(),
            _feature(place_id="no-name", name=None),
            _feature(place_id="blank-name", name="  "),
        ]
    })

    async def call():
        return await provider.search(("markets",), bbox="77.20,28.62,77.22,28.64")

    try:
        assert [place.geoapify_place_id for place in _run(call())] == ["central-market-1"]
    finally:
        _run(client.aclose())


@pytest.mark.parametrize(
    ("status", "code", "detail"),
    [
        (401, "AUTHENTICATION", "authentication failed"),
        (403, "AUTHENTICATION", "authentication failed"),
        (429, "RATE_LIMIT", "rate limit"),
        (500, "SERVER_ERROR", "server error"),
        (503, "SERVER_ERROR", "server error"),
        (400, "HTTP_ERROR", "request failed"),
    ],
)
def test_http_errors_are_classified_without_provider_body(status, code, detail):
    provider, client, _ = _provider(status=status, body=SECRET_KEY)

    async def call():
        await provider.search(("markets",), bbox="77.20,28.62,77.22,28.64")

    try:
        with pytest.raises(GeoapifyPlacesError) as raised:
            _run(call())
        assert raised.value.code == code
        assert raised.value.upstream_status == status
        assert detail in str(raised.value).lower()
        assert SECRET_KEY not in str(raised.value)
    finally:
        _run(client.aclose())


def test_timeout_and_network_errors_are_distinct():
    provider = GeoapifyPlacesProvider(SECRET_KEY, client=MagicMock())
    provider._client.get = AsyncMock(side_effect=httpx.ReadTimeout(SECRET_KEY))

    async def call():
        await provider.search(("markets",), bbox="77.20,28.62,77.22,28.64")

    with pytest.raises(GeoapifyPlacesError, match="timed out") as timeout_error:
        _run(call())
    assert timeout_error.value.code == "TIMEOUT"
    assert SECRET_KEY not in str(timeout_error.value)

    provider._client.get = AsyncMock(side_effect=httpx.ConnectError(SECRET_KEY))
    with pytest.raises(GeoapifyPlacesError, match="Could not reach") as network_error:
        _run(call())
    assert network_error.value.code == "NETWORK"
    assert SECRET_KEY not in str(network_error.value)


def test_cancellation_propagates_to_the_async_provider_request():
    provider = GeoapifyPlacesProvider(SECRET_KEY, client=MagicMock())
    started = asyncio.Event()

    async def blocked_get(*_args, **_kwargs):
        started.set()
        await asyncio.Event().wait()

    provider._client.get = blocked_get

    async def cancel_request():
        task = asyncio.create_task(
            provider.search(("markets",), bbox="77.20,28.62,77.22,28.64")
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _run(cancel_request())


def test_missing_api_key_fails_without_network_access():
    provider = GeoapifyPlacesProvider(None, client=MagicMock())
    provider._client.get = AsyncMock()

    async def call():
        await provider.search(("markets",), bbox="77.20,28.62,77.22,28.64")

    with pytest.raises(GeoapifyPlacesError, match="not configured") as raised:
        _run(call())
    assert raised.value.code == "MISSING_API_KEY"
    provider._client.get.assert_not_awaited()


def test_poi_endpoint_returns_the_normalized_frontend_contract(monkeypatch):
    from fastapi.testclient import TestClient
    from backend import api as api_mod

    expected_place = GeoapifyPlaceResult(
        id="geoapify-hospital-1",
        name="Central Hospital",
        category="hospitals",
        latitude=28.62,
        longitude=77.21,
        position=(28.62, 77.21),
        address="Central Delhi, India",
        photo_url=None,
        source="geoapify",
        geoapify_place_id="hospital-1",
        geoapify_category="healthcare.hospital",
    )

    class FakeProvider:
        def __init__(self):
            self.call = None

        async def search(self, categories, *, bbox, limit, request_id=None):
            self.call = (categories, bbox, limit, request_id)
            return [expected_place]

    fake_provider = FakeProvider()
    monkeypatch.setattr(api_mod, "_geoapify_provider", fake_provider)
    test_client = TestClient(api_mod.app, raise_server_exceptions=False)
    response = test_client.get(
        "/api/pois?categories=hospitals&bbox=77.20,28.62,77.22,28.64&limit=24",
        headers={"X-POI-Request-ID": "poi-42"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    assert payload["results"][0]["id"] == "geoapify-hospital-1"
    assert payload["results"][0]["position"] == [28.62, 77.21]
    assert payload["results"][0]["category"] == "hospitals"
    assert fake_provider.call == (("hospitals",), (77.2, 28.62, 77.22, 28.64), 24, "poi-42")


def test_route_corridor_endpoint_preserves_poi_contract_and_passes_selected_geometry(monkeypatch):
    from fastapi.testclient import TestClient
    from backend import api as api_mod

    expected_place = GeoapifyPlaceResult(
        id="geoapify-hospital-1",
        name="Central Hospital",
        category="hospitals",
        latitude=28.62,
        longitude=77.21,
        position=(28.62, 77.21),
        address="Central Delhi, India",
        photo_url=None,
        source="geoapify",
        geoapify_place_id="hospital-1",
        geoapify_category="healthcare.hospital",
    )

    class FakeProvider:
        def __init__(self):
            self.call = None

        async def search_along_route(
            self, categories, *, route_geometry, corridor_meters, limit, request_id=None
        ):
            self.call = (categories, route_geometry, corridor_meters, limit, request_id)
            return [expected_place]

    fake_provider = FakeProvider()
    monkeypatch.setattr(api_mod, "_geoapify_provider", fake_provider)
    test_client = TestClient(api_mod.app, raise_server_exceptions=False)
    route_geometry = {
        "type": "LineString",
        "coordinates": [[77.20, 28.62], [77.22, 28.64]],
    }
    response = test_client.post(
        "/api/pois/route",
        json={
            "categories": ["hospitals"],
            "route_geometry": route_geometry,
            "corridor_meters": 500,
            "limit": 24,
        },
        headers={"X-POI-Request-ID": "route-poi-42"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    assert payload["results"][0]["id"] == "geoapify-hospital-1"
    assert payload["results"][0]["position"] == [28.62, 77.21]
    assert fake_provider.call == (["hospitals"], route_geometry, 500.0, 24, "route-poi-42")


def test_route_corridor_endpoint_rejects_malformed_geometry_before_provider_call(monkeypatch):
    from fastapi.testclient import TestClient
    from backend import api as api_mod

    class FakeProvider:
        called = False

        async def search_along_route(self, *_args, **_kwargs):
            self.called = True
            return []

    fake_provider = FakeProvider()
    monkeypatch.setattr(api_mod, "_geoapify_provider", fake_provider)
    test_client = TestClient(api_mod.app, raise_server_exceptions=False)
    response = test_client.post(
        "/api/pois/route",
        json={
            "categories": ["shops"],
            "route_geometry": {"type": "LineString", "coordinates": [[77.2, 28.62]]},
            "corridor_meters": 500,
            "limit": 24,
        },
    )

    assert response.status_code == 422
    assert fake_provider.called is False


def test_api_key_is_not_logged_or_returned_in_exceptions_or_api_responses(caplog, monkeypatch):
    provider, client, _ = _provider(status=403, body=SECRET_KEY)

    async def call():
        await provider.search(("markets",), bbox="77.20,28.62,77.22,28.64")

    try:
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(GeoapifyPlacesError) as raised:
                _run(call())
        assert SECRET_KEY not in str(raised.value)
        assert SECRET_KEY not in repr(raised.value)
        assert SECRET_KEY not in caplog.text

        from fastapi.testclient import TestClient
        from backend import api as api_mod

        class FailingProvider:
            async def search(self, *_args, **_kwargs):
                raise GeoapifyPlacesError(
                    "Geoapify Places authentication failed (HTTP 403).",
                    code="AUTHENTICATION",
                    upstream_status=403,
                )

        monkeypatch.setattr(api_mod, "_geoapify_provider", FailingProvider())
        test_client = TestClient(api_mod.app, raise_server_exceptions=False)
        response = test_client.get(
            "/api/pois?categories=markets&bbox=77.20,28.62,77.22,28.64"
        )
        assert response.status_code == 502
        assert "authentication failed" in response.text
        assert SECRET_KEY not in response.text
    finally:
        _run(client.aclose())
