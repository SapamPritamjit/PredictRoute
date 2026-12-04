"""Bounded Geoapify nearby-place discovery."""
from __future__ import annotations

import hashlib
import logging
import math
import os
import threading
import time
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)
GEOAPIFY_PLACES_URL = "https://api.geoapify.com/v2/places"
UPSTREAM_TIMEOUT_S = 5.0
MAX_LIMIT = 60
DEFAULT_LIMIT = 60
MAX_RESPONSE_BYTES = 1_000_000
MAX_VIEWPORT_SPAN_DEGREES = 1.0
CACHE_TTL_S = 300.0
MAX_CACHE_ENTRIES = 256

CATEGORY_LABELS = {
    "shops": "Shops",
    "hospitals": "Hospitals",
    "markets": "Markets",
    "parking": "Parking",
}
CATEGORY_MAPPING = {
    "shops": ("commercial",),
    "hospitals": ("healthcare.hospital",),
    "markets": ("commercial.supermarket", "commercial.marketplace"),
    "parking": ("parking",),
}


class GeoapifyError(RuntimeError):
    """Safe provider error; messages never include a URL, key, or response body."""


class GeoapifyNotConfiguredError(GeoapifyError):
    pass


class GeoapifyTimeoutError(GeoapifyError):
    pass


class GeoapifyProviderError(GeoapifyError):
    pass


@dataclass(frozen=True, slots=True)
class NearbyPlace:
    id: str
    name: str
    latitude: float
    longitude: float
    category: str
    category_label: str
    display_name: str
    categories: tuple[str, ...] = ()
    phone: str | None = None
    website: str | None = None
    opening_hours: str | None = None


class _ResultCache:
    """Small process-local TTL cache with bounded storage."""

    def __init__(self, max_entries: int = MAX_CACHE_ENTRIES, ttl: float = CACHE_TTL_S):
        self._max_entries = max_entries
        self._ttl = ttl
        self._entries: dict[str, tuple[float, list[NearbyPlace]]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> list[NearbyPlace] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            created, results = entry
            if now - created > self._ttl:
                del self._entries[key]
                return None
            return results

    def put(self, key: str, results: list[NearbyPlace]) -> None:
        with self._lock:
            if key not in self._entries and len(self._entries) >= self._max_entries:
                oldest = min(self._entries, key=lambda item: self._entries[item][0])
                del self._entries[oldest]
            self._entries[key] = (time.monotonic(), results)


class GeoapifyPlacesProvider:
    """Queries Geoapify once per category and visible map rectangle."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = GEOAPIFY_PLACES_URL,
        timeout: float = UPSTREAM_TIMEOUT_S,
        client: httpx.Client | None = None,
    ):
        configured_key = api_key if api_key is not None else os.environ.get("GEOAPIFY_API_KEY", "")
        self._api_key = configured_key.strip() or None
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._client = client or httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "PredictRoute/0.1 nearby POI discovery"},
        )
        self._cache = _ResultCache()
        self._flight_lock = threading.Lock()
        self._inflight: dict[str, Future[list[NearbyPlace]]] = {}

    @property
    def available(self) -> bool:
        return self._api_key is not None

    def close(self) -> None:
        self._client.close()

    def search(
        self,
        category: str,
        *,
        west: float,
        south: float,
        east: float,
        north: float,
        limit: int = DEFAULT_LIMIT,
    ) -> list[NearbyPlace]:
        if not self.available:
            raise GeoapifyNotConfiguredError("Nearby POI discovery is not configured.")
        self._validate_request(category, west, south, east, north)
        safe_limit = max(1, min(int(limit), MAX_LIMIT))
        rounded = tuple(round(value, 4) for value in (west, south, east, north))
        cache_key = f"{category}|{rounded}|{safe_limit}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        owner = False
        with self._flight_lock:
            future = self._inflight.get(cache_key)
            if future is None:
                cached = self._cache.get(cache_key)
                if cached is not None:
                    return cached
                future = Future()
                self._inflight[cache_key] = future
                owner = True
        if not owner:
            try:
                return future.result(timeout=self._timeout + 1.0)
            except FutureTimeoutError as exc:
                raise GeoapifyTimeoutError("Nearby places request timed out.") from exc
        try:
            results = self._fetch(category, *rounded, safe_limit)
            self._cache.put(cache_key, results)
            future.set_result(results)
            return results
        except Exception as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._flight_lock:
                if self._inflight.get(cache_key) is future:
                    del self._inflight[cache_key]

    @staticmethod
    def _validate_request(
        category: str, west: float, south: float, east: float, north: float
    ) -> None:
        if category not in CATEGORY_MAPPING:
            raise ValueError("Unsupported nearby-place category.")
        values = (west, south, east, north)
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in values):
            raise ValueError("Viewport coordinates must be numeric.")
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Viewport coordinates must be finite.")
        if not (-180 <= west <= 180 and -180 <= east <= 180):
            raise ValueError("Viewport longitude is outside the valid range.")
        if not (-90 <= south <= 90 and -90 <= north <= 90):
            raise ValueError("Viewport latitude is outside the valid range.")
        if west >= east or south >= north:
            raise ValueError("Viewport bounds must be ordered west/south to east/north.")
        if east - west > MAX_VIEWPORT_SPAN_DEGREES or north - south > MAX_VIEWPORT_SPAN_DEGREES:
            raise ValueError("Zoom in to search a smaller map viewport.")

    def _fetch(
        self, category: str, west: float, south: float, east: float, north: float,
        limit: int,
    ) -> list[NearbyPlace]:
        params = {
            "categories": ",".join(CATEGORY_MAPPING[category]),
            "filter": f"rect:{west},{south},{east},{north}",
            "limit": limit,
            "lang": "en",
            "apiKey": self._api_key,
        }
        try:
            response = self._client.get(self._base_url, params=params, timeout=self._timeout)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            logger.warning("Geoapify nearby request timed out")
            raise GeoapifyTimeoutError("Nearby places request timed out.") from exc
        except httpx.HTTPStatusError as exc:
            logger.warning("Geoapify nearby request returned HTTP %s", exc.response.status_code)
            raise GeoapifyProviderError("Nearby places provider returned an error.") from exc
        except httpx.RequestError as exc:
            logger.warning("Geoapify nearby request failed (%s)", type(exc).__name__)
            raise GeoapifyProviderError("Nearby places provider is unavailable.") from exc

        if len(response.content) > MAX_RESPONSE_BYTES:
            raise GeoapifyProviderError("Nearby places response exceeded the size limit.")
        try:
            data = response.json()
        except Exception as exc:
            raise GeoapifyProviderError("Nearby places provider returned invalid data.") from exc
        if not isinstance(data, dict):
            raise GeoapifyProviderError("Nearby places provider returned invalid data.")
        return self._parse_response(data, category, limit)

    @classmethod
    def _parse_response(
        cls, data: dict[str, Any], category: str, limit: int = MAX_LIMIT
    ) -> list[NearbyPlace]:
        features = data.get("features")
        if not isinstance(features, list):
            raise GeoapifyProviderError("Nearby places provider returned invalid data.")
        results: list[NearbyPlace] = []
        seen: set[str] = set()
        for feature in features:
            if not isinstance(feature, dict):
                continue
            properties = feature.get("properties")
            if not isinstance(properties, dict):
                continue
            name = cls._text(properties.get("name"), 200)
            if not name:
                continue
            latitude, longitude = cls._coordinates(feature, properties)
            if latitude is None or longitude is None:
                continue
            address = cls._address(properties)
            place_id = cls._text(properties.get("place_id"), 160)
            if not place_id:
                signature = f"{name.casefold()}|{latitude:.6f}|{longitude:.6f}|{category}|{address}"
                place_id = "geoapify:" + hashlib.sha256(signature.encode("utf-8")).hexdigest()[:32]
            if place_id in seen:
                continue
            seen.add(place_id)
            raw_categories = properties.get("categories")
            categories = (
                tuple(
                    item.strip()[:120]
                    for item in raw_categories
                    if isinstance(item, str) and item.strip()
                )[:12]
                if isinstance(raw_categories, list)
                else ()
            )
            results.append(NearbyPlace(
                id=place_id,
                name=name,
                latitude=latitude,
                longitude=longitude,
                category=category,
                category_label=CATEGORY_LABELS[category],
                display_name=address,
                categories=categories,
                phone=cls._metadata(properties, "phone"),
                website=cls._website(properties),
                opening_hours=cls._metadata(properties, "opening_hours", "openingHours"),
            ))
            if len(results) >= max(1, min(int(limit), MAX_LIMIT)):
                break
        return results

    @staticmethod
    def _coordinates(
        feature: dict[str, Any], properties: dict[str, Any]
    ) -> tuple[float | None, float | None]:
        latitude = properties.get("lat")
        longitude = properties.get("lon")
        if latitude is None or longitude is None:
            geometry = feature.get("geometry")
            coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
            if not isinstance(coords, (list, tuple)) or len(coords) < 2:
                return None, None
            longitude, latitude = coords[0], coords[1]
        if isinstance(latitude, bool) or isinstance(longitude, bool):
            return None, None
        try:
            lat_value = float(latitude)
            lon_value = float(longitude)
        except (TypeError, ValueError, OverflowError):
            return None, None
        if not math.isfinite(lat_value) or not math.isfinite(lon_value):
            return None, None
        if not (-90 <= lat_value <= 90 and -180 <= lon_value <= 180):
            return None, None
        return lat_value, lon_value

    @classmethod
    def _address(cls, properties: dict[str, Any]) -> str:
        formatted = cls._text(properties.get("formatted"), 500)
        if formatted:
            return formatted
        parts = [
            cls._text(properties.get("address_line1"), 220),
            cls._text(properties.get("address_line2"), 220),
        ]
        return ", ".join(part for part in parts if part)[:500]

    @staticmethod
    def _text(value: Any, max_length: int) -> str:
        return value.strip()[:max_length] if isinstance(value, str) else ""

    @classmethod
    def _raw_property(cls, properties: dict[str, Any], key: str) -> Any:
        value = properties.get(key)
        contact = properties.get("contact")
        if value is None and isinstance(contact, dict):
            value = contact.get(key)
        datasource = properties.get("datasource")
        raw = datasource.get("raw") if isinstance(datasource, dict) else None
        if value is None and isinstance(raw, dict):
            value = raw.get(f"contact:{key}", raw.get(key))
        return value

    @classmethod
    def _metadata(cls, properties: dict[str, Any], *keys: str) -> str | None:
        for key in keys:
            value = cls._raw_property(properties, key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:300]
        return None

    @classmethod
    def _website(cls, properties: dict[str, Any]) -> str | None:
        value = cls._raw_property(properties, "website")
        if not isinstance(value, str):
            return None
        website = value.strip()[:500]
        parsed = urlsplit(website)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            return None
        return website
