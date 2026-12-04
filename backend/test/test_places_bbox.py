"""Regression tests for viewport-bounded Photon autocomplete."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend.places import PhotonProvider, _TTLCache, parse_photon_bbox


VALID_BBOX = (77.08771, 28.47939, 77.33879, 28.64956)


def test_photon_bbox_parser_validates_order_and_bounds():
    assert parse_photon_bbox("77.08771,28.47939,77.33879,28.64956") == VALID_BBOX
    with pytest.raises(ValueError, match="bbox"):
        parse_photon_bbox("77.3,28.6,77.0,28.7")


def test_different_bounding_boxes_do_not_share_cached_results():
    cache = _TTLCache(max_entries=10, ttl=60.0)
    other_bbox = (77.1, 28.5, 77.4, 28.8)
    cache.put("q", 28.6, 77.2, 5, [], VALID_BBOX)
    assert cache.get("q", 28.6, 77.2, 5, VALID_BBOX) == []
    assert cache.get("q", 28.6, 77.2, 5, other_bbox) is None


def test_provider_passes_bbox_and_location_bias_to_photon():
    provider = PhotonProvider(rate_limit_interval=0.0)
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json.return_value = {"features": []}
    try:
        with patch.object(provider._client, "get", return_value=response) as mock_get:
            provider.search("Delhi", lat=28.6139, lon=77.209, bbox=VALID_BBOX)
        params = mock_get.call_args.kwargs["params"]
        assert params["lat"] == 28.6139
        assert params["lon"] == 77.209
        assert params["bbox"] == "77.08771,28.47939,77.33879,28.64956"
    finally:
        provider.close()


def test_places_endpoint_validates_bbox_before_provider_call():
    from backend import api as api_mod

    original_provider = api_mod._provider
    mock_provider = MagicMock()
    api_mod._provider = mock_provider
    try:
        client = TestClient(api_mod.app, raise_server_exceptions=False)
        response = client.get("/api/places?q=Delhi&bbox=77.3,28.6,77.0,28.7")
        assert response.status_code == 422
        assert "bbox" in response.json()["detail"].lower()
        mock_provider.search.assert_not_called()
    finally:
        api_mod._provider = original_provider


def test_places_endpoint_passes_bbox_and_bias_to_provider():
    from backend import api as api_mod

    original_provider = api_mod._provider
    mock_provider = MagicMock()
    mock_provider.search.return_value = []
    api_mod._provider = mock_provider
    try:
        client = TestClient(api_mod.app, raise_server_exceptions=False)
        response = client.get(
            "/api/places?q=Delhi&lat=28.6139&lon=77.209"
            "&bbox=77.08771,28.47939,77.33879,28.64956"
        )
        assert response.status_code == 200
        mock_provider.search.assert_called_once_with(
            "Delhi", lat=28.6139, lon=77.209, limit=5, bbox=VALID_BBOX,
        )
    finally:
        api_mod._provider = original_provider
