"""Place-search provider abstraction.

    User text query
      → PlaceSearchProvider.search(query, lat?, lon?, limit)
      → list[PlaceResult]

Photon is the default provider.  The abstraction is thin enough that swapping
to Nominatim, LocationIQ, or any other REST geocoder requires only a new
``PlaceSearchProvider`` subclass — no changes to the API layer or frontend.
"""
from __future__ import annotations

import hashlib
import logging
import math
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


def parse_photon_bbox(value: str | None) -> tuple[float, float, float, float] | None:
    """Parse a Photon bbox in minLon,minLat,maxLon,maxLat order."""
    if value is None:
        return None
    try:
        coordinates = tuple(float(part.strip()) for part in value.split(","))
    except (TypeError, ValueError):
        raise ValueError("bbox must contain four numeric coordinates") from None
    if len(coordinates) != 4 or not all(math.isfinite(coordinate) for coordinate in coordinates):
        raise ValueError("bbox must contain four finite coordinates")

    min_lon, min_lat, max_lon, max_lat = coordinates
    if (
        not -180 <= min_lon < max_lon <= 180
        or not -90 <= min_lat < max_lat <= 90
    ):
        raise ValueError("bbox must be ordered minLon,minLat,maxLon,maxLat within geographic limits")
    return coordinates


# ── Limits ──────────────────────────────────────────────────────
MAX_QUERY_LENGTH = 200
MIN_LIMIT = 1
MAX_LIMIT = 10
DEFAULT_LIMIT = 5
UPSTREAM_TIMEOUT_S = 5.0
REQUEST_INTERVAL_S = 1.1  # respect 1 req/s public server policy
CACHE_TTL_S = 3600.0  # 1 hour
MAX_CACHE_ENTRIES = 512


class PhotonProviderError(RuntimeError):
    """Raised when Photon cannot provide a valid search response."""


class PhotonTimeoutError(PhotonProviderError):
    """Raised when Photon does not respond before the configured timeout."""


# ── Normalised result ───────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class PlaceResult:
    name: str
    latitude: float
    longitude: float
    display_name: str
    place_type: str
    osm_type: str


# ── Provider abstraction ────────────────────────────────────────
class PlaceSearchProvider(ABC):
    @abstractmethod
    def search(
        self,
        query: str,
        *,
        lat: float | None = None,
        lon: float | None = None,
        limit: int = DEFAULT_LIMIT,
        bbox: tuple[float, float, float, float] | None = None,
    ) -> list[PlaceResult]:
        ...


# ── Rate limiter (thread-safe) ─────────────────────────────────
class _RateLimiter:
    def __init__(self, interval: float):
        self._interval = interval
        self._last = 0.0
        self._lock = threading.Lock()

    def wait(self):
        with self._lock:
            now = time.monotonic()
            gap = self._interval - (now - self._last)
            if gap > 0:
                time.sleep(gap)
            self._last = time.monotonic()


# ── Simple TTL cache ───────────────────────────────────────────
class _TTLCache:
    """Dict-based cache with per-entry TTL and max-size eviction."""

    def __init__(self, max_entries: int = MAX_CACHE_ENTRIES, ttl: float = CACHE_TTL_S):
        self._max = max_entries
        self._ttl = ttl
        self._store: dict[str, tuple[float, list[PlaceResult]]] = {}
        self._lock = threading.Lock()

    def _key(
        self,
        query: str,
        lat: float | None,
        lon: float | None,
        limit: int,
        bbox: tuple[float, float, float, float] | None = None,
    ) -> str:
        raw = f"{query}|{lat}|{lon}|{limit}|{bbox}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def get(
        self,
        query: str,
        lat: float | None,
        lon: float | None,
        limit: int,
        bbox: tuple[float, float, float, float] | None = None,
    ):
        k = self._key(query, lat, lon, limit, bbox)
        with self._lock:
            entry = self._store.get(k)
            if entry is None:
                return None
            ts, results = entry
            if time.monotonic() - ts > self._ttl:
                del self._store[k]
                return None
            return results

    def put(
        self,
        query: str,
        lat: float | None,
        lon: float | None,
        limit: int,
        results: list[PlaceResult],
        bbox: tuple[float, float, float, float] | None = None,
    ):
        k = self._key(query, lat, lon, limit, bbox)
        with self._lock:
            if len(self._store) >= self._max:
                oldest_key = min(self._store, key=lambda k2: self._store[k2][0])
                del self._store[oldest_key]
            self._store[k] = (time.monotonic(), results)

    def clear(self):
        with self._lock:
            self._store.clear()


# ── Photon provider ────────────────────────────────────────────
class PhotonProvider(PlaceSearchProvider):
    """Photon (komoot) geocoder — free, no API key, search-as-you-type."""

    def __init__(
        self,
        base_url: str = "https://photon.komoot.io",
        timeout: float = UPSTREAM_TIMEOUT_S,
        rate_limit_interval: float = REQUEST_INTERVAL_S,
    ):
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._limiter = _RateLimiter(rate_limit_interval)
        self._cache = _TTLCache()
        self._client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "PredictRoute/0.1 (student-project; github.com/predict-route)"},
        )

    # ── public ──
    def search(
        self,
        query: str,
        *,
        lat: float | None = None,
        lon: float | None = None,
        limit: int = DEFAULT_LIMIT,
        bbox: tuple[float, float, float, float] | None = None,
    ) -> list[PlaceResult]:
        query = query.strip()
        if not query or len(query) > MAX_QUERY_LENGTH:
            return []

        limit = max(MIN_LIMIT, min(limit, MAX_LIMIT))

        cached = self._cache.get(query, lat, lon, limit, bbox)
        if cached is not None:
            return cached

        self._limiter.wait()

        params: dict = {"q": query, "limit": limit, "lang": "en"}
        if lat is not None and lon is not None:
            params["lat"] = round(lat, 4)
            params["lon"] = round(lon, 4)
        if bbox is not None:
            params["bbox"] = ",".join(str(round(coordinate, 6)) for coordinate in bbox)

        try:
            resp = self._client.get(f"{self._base_url}/api/", params=params)
            resp.raise_for_status()
        except httpx.TimeoutException as exc:
            logger.warning("Photon timeout for query=%s", query)
            raise PhotonTimeoutError("Photon search timed out") from exc
        except httpx.HTTPStatusError as exc:
            logger.warning("Photon HTTP %s for query=%s", exc.response.status_code, query)
            raise PhotonProviderError(
                f"Photon returned HTTP {exc.response.status_code}"
            ) from exc
        except httpx.RequestError as exc:
            logger.warning("Photon request error for query=%s: %s", query, exc)
            raise PhotonProviderError("Photon request failed") from exc

        try:
            data = resp.json()
        except Exception as exc:
            logger.warning("Photon invalid JSON for query=%s", query)
            raise PhotonProviderError("Photon returned invalid JSON") from exc

        results = self._normalise(data)
        self._cache.put(query, lat, lon, limit, results, bbox)
        return results

    def close(self):
        self._client.close()

    # ── internal ──
    @staticmethod
    def _normalise(data: dict) -> list[PlaceResult]:
        """Convert Photon GeoJSON features to PlaceResult list."""
        if not isinstance(data, dict) or not isinstance(data.get("features"), list):
            raise PhotonProviderError("Photon returned an invalid search response")
        features = data["features"]
        results: list[PlaceResult] = []
        for feature in features:
            if not isinstance(feature, dict):
                continue
            properties = feature.get("properties", {})
            geometry = feature.get("geometry", {})
            if not isinstance(properties, dict) or not isinstance(geometry, dict):
                continue
            coordinates = geometry.get("coordinates")
            if not isinstance(coordinates, (list, tuple)) or len(coordinates) < 2:
                continue
            if isinstance(coordinates[0], bool) or isinstance(coordinates[1], bool):
                continue
            try:
                longitude = float(coordinates[0])
                latitude = float(coordinates[1])
            except (TypeError, ValueError, OverflowError):
                continue
            if (
                not math.isfinite(latitude)
                or not math.isfinite(longitude)
                or not -90 <= latitude <= 90
                or not -180 <= longitude <= 180
            ):
                continue

            name = next(
                (
                    value.strip()
                    for key in ("name", "locality", "district", "city")
                    if isinstance((value := properties.get(key)), str) and value.strip()
                ),
                "",
            )
            display_keys = (
                "name", "housenumber", "street", "locality", "district",
                "suburb", "city", "county", "state", "country",
            )
            display_parts = [
                value.strip()
                for key in display_keys
                if isinstance((value := properties.get(key)), str) and value.strip()
            ]
            display_name = ", ".join(dict.fromkeys(display_parts))

            place_type = properties.get("type") or properties.get("osm_value") or ""
            osm_type = properties.get("osm_type") or ""
            results.append(
                PlaceResult(
                    name=name,
                    latitude=latitude,
                    longitude=longitude,
                    display_name=display_name,
                    place_type=place_type if isinstance(place_type, str) else "",
                    osm_type=osm_type if isinstance(osm_type, str) else "",
                )
            )
        if features and not results:
            raise PhotonProviderError("Photon returned no valid search results")
        return results
