"""Geoapify Places API adapter for viewport-only POI discovery."""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import Any, Iterable

import httpx

GEOAPIFY_PLACES_URL = "https://api.geoapify.com/v2/places"
DEFAULT_TIMEOUT_SECONDS = 6.0
DEFAULT_RESULT_LIMIT = 150
MAX_RESULT_LIMIT = 500
MAX_ROUTE_VERTICES = 10_000
MAX_ROUTE_BUFFER_METERS = 100_000
logger = logging.getLogger(__name__)

# These identifiers are listed in Geoapify's official supported-category
# reference. Shops deliberately use specific retail categories rather than the
# broad ``commercial`` parent, which also includes non-retail trade categories.
GEOAPIFY_CATEGORY_MAPPING: dict[str, tuple[str, ...]] = {
    "shops": (
        "commercial.antiques",
        "commercial.art",
        "commercial.baby_goods",
        "commercial.bag",
        "commercial.books",
        "commercial.chemist",
        "commercial.clothing",
        "commercial.convenience",
        "commercial.department_store",
        "commercial.discount_store",
        "commercial.elektronics",
        "commercial.florist",
        "commercial.food_and_drink",
        "commercial.furniture_and_interior",
        "commercial.gift_and_souvenir",
        "commercial.health_and_beauty",
        "commercial.hobby",
        "commercial.houseware_and_hardware",
        "commercial.jewelry",
        "commercial.kiosk",
        "commercial.newsagent",
        "commercial.outdoor_and_sport",
        "commercial.pet",
        "commercial.second_hand",
        "commercial.shopping_mall",
        "commercial.smoking",
        "commercial.stationery",
        "commercial.supermarket",
        "commercial.tickets_and_lottery",
        "commercial.toy_and_game",
        "commercial.vehicle",
        "commercial.watches",
        "healthcare.pharmacy",
    ),
    "hospitals": ("healthcare.hospital",),
    "markets": ("commercial.marketplace",),
    "parking": ("parking.cars",),
}
SUPPORTED_UI_CATEGORIES = frozenset(GEOAPIFY_CATEGORY_MAPPING)


class GeoapifyPlacesError(RuntimeError):
    """Safe provider failure containing no request URL or credential data."""

    def __init__(self, message: str, *, code: str, upstream_status: int | None = None):
        super().__init__(message)
        self.code = code
        self.upstream_status = upstream_status


def parse_geoapify_bbox(value: str | Iterable[float]) -> tuple[float, float, float, float]:
    """Parse a bbox in Geoapify order: minLon,minLat,maxLon,maxLat."""
    try:
        coordinates = tuple(float(part.strip()) for part in value.split(",")) if isinstance(value, str) else tuple(float(part) for part in value)
    except (TypeError, ValueError, OverflowError):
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


def parse_geoapify_route_geometry(value: Any) -> dict[str, Any]:
    """Validate a GeoJSON LineString in Geoapify's [longitude, latitude] order."""
    if not isinstance(value, dict) or value.get("type") != "LineString":
        raise ValueError("route_geometry must be a GeoJSON LineString")
    coordinates = value.get("coordinates")
    if (
        not isinstance(coordinates, list)
        or not 2 <= len(coordinates) <= MAX_ROUTE_VERTICES
    ):
        raise ValueError(
            f"route_geometry must contain between 2 and {MAX_ROUTE_VERTICES} positions"
        )

    normalized: list[list[float]] = []
    for coordinate in coordinates:
        if not isinstance(coordinate, (list, tuple)) or len(coordinate) != 2:
            raise ValueError("route_geometry positions must be [longitude, latitude] pairs")
        longitude, latitude = coordinate
        if (
            isinstance(longitude, bool)
            or isinstance(latitude, bool)
            or not isinstance(longitude, (int, float))
            or not isinstance(latitude, (int, float))
        ):
            raise ValueError("route_geometry coordinates must be numeric")
        longitude = float(longitude)
        latitude = float(latitude)
        if (
            not math.isfinite(longitude)
            or not math.isfinite(latitude)
            or not -180 <= longitude <= 180
            or not -90 <= latitude <= 90
        ):
            raise ValueError("route_geometry coordinates must be finite geographic positions")
        normalized.append([longitude, latitude])

    return {"type": "LineString", "coordinates": normalized}


def _category_for_feature(
    feature_categories: list[Any],
    selected_categories: tuple[str, ...],
) -> tuple[str, str] | None:
    valid_feature_categories = [
        category.strip()
        for category in feature_categories
        if isinstance(category, str) and category.strip()
    ]
    for ui_category in selected_categories:
        supported = GEOAPIFY_CATEGORY_MAPPING[ui_category]
        for feature_category in valid_feature_categories:
            for supported_category in supported:
                if (
                    feature_category == supported_category
                    or feature_category.startswith(f"{supported_category}.")
                ):
                    return ui_category, feature_category
    return None


@dataclass(frozen=True, slots=True)
class GeoapifyPlaceResult:
    id: str
    name: str
    category: str
    latitude: float
    longitude: float
    position: tuple[float, float]
    address: str | None
    photo_url: str | None
    source: str
    geoapify_place_id: str
    geoapify_category: str
    osm_type: None = None
    osm_id: None = None
    osm_value: None = None

    def as_api_result(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "position": list(self.position),
            "address": self.address,
            "photoUrl": self.photo_url,
            "source": self.source,
            "geoapifyPlaceId": self.geoapify_place_id,
            "geoapifyCategory": self.geoapify_category,
            "osmType": self.osm_type,
            "osmId": self.osm_id,
            "osmValue": self.osm_value,
        }


class GeoapifyPlacesProvider:
    """Async Geoapify client with bounded requests and injectable HTTP client."""

    def __init__(
        self,
        api_key: str | None,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        result_limit: int = DEFAULT_RESULT_LIMIT,
        client: httpx.AsyncClient | None = None,
    ):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        if timeout > 15:
            raise ValueError("timeout must not exceed 15 seconds")
        if not isinstance(result_limit, int) or isinstance(result_limit, bool) or not 1 <= result_limit <= MAX_RESULT_LIMIT:
            raise ValueError(f"result_limit must be between 1 and {MAX_RESULT_LIMIT}")
        self._api_key = api_key.strip() if isinstance(api_key, str) else ""
        self._timeout = timeout
        self._result_limit = result_limit
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None
        self._api_request_count = 0

    async def search(
        self,
        categories: Iterable[str],
        *,
        bbox: str | Iterable[float],
        limit: int | None = None,
        request_id: str | None = None,
    ) -> list[GeoapifyPlaceResult]:
        if not self._api_key:
            raise GeoapifyPlacesError(
                "Geoapify Places API key is not configured.", code="MISSING_API_KEY"
            )

        selected_categories = tuple(dict.fromkeys(
            category for category in categories if category in SUPPORTED_UI_CATEGORIES
        ))
        if not selected_categories:
            raise ValueError("At least one supported POI category is required")
        normalized_bbox = parse_geoapify_bbox(bbox)
        requested_limit = self._result_limit if limit is None else limit
        if not isinstance(requested_limit, int) or isinstance(requested_limit, bool) or requested_limit < 1:
            raise ValueError("limit must be a positive integer")
        bounded_limit = min(requested_limit, self._result_limit, MAX_RESULT_LIMIT)
        geoapify_categories = tuple(dict.fromkeys(
            category
            for ui_category in selected_categories
            for category in GEOAPIFY_CATEGORY_MAPPING[ui_category]
        ))
        params = {
            "categories": ",".join(geoapify_categories),
            "filter": "rect:" + ",".join(
                format(coordinate, ".8g") for coordinate in normalized_bbox
            ),
            "lang": "en",
            "limit": bounded_limit,
        }

        self._api_request_count += 1
        api_request_number = self._api_request_count
        request_started_at = time.perf_counter()
        provider_wait_ms = None
        json_parse_ms = None
        normalization_ms = None

        def log_completion(
            *,
            status: int | None,
            feature_count: int | None = None,
            normalized_feature_count: int | None = None,
            error_code: str | None = None,
        ) -> None:
            logger.info(
                "[POI] Geoapify API call completed %s",
                {
                    "request_id": request_id,
                    "provider_api_request_number": api_request_number,
                    "geoapify_api_calls_per_search": 1,
                    "selected_categories": selected_categories,
                    "category_filter_count": len(geoapify_categories),
                    "bbox": normalized_bbox,
                    "result_limit": bounded_limit,
                    "status": status,
                    "feature_count": feature_count,
                    "normalized_feature_count": normalized_feature_count,
                    "provider_wait_ms": round(provider_wait_ms, 2) if provider_wait_ms is not None else None,
                    "json_parse_ms": round(json_parse_ms, 2) if json_parse_ms is not None else None,
                    "normalization_ms": round(normalization_ms, 2) if normalization_ms is not None else None,
                    "elapsed_ms": round((time.perf_counter() - request_started_at) * 1000, 2),
                    "error_code": error_code,
                },
            )

        provider_wait_started_at = time.perf_counter()
        try:
            response = await self._client.get(
                GEOAPIFY_PLACES_URL,
                params=params,
                headers={"x-api-key": self._api_key},
                timeout=self._timeout,
            )
            provider_wait_ms = (time.perf_counter() - provider_wait_started_at) * 1000
        except httpx.TimeoutException:
            provider_wait_ms = (time.perf_counter() - provider_wait_started_at) * 1000
            log_completion(status=None, error_code="TIMEOUT")
            raise GeoapifyPlacesError(
                "Geoapify Places request timed out.", code="TIMEOUT"
            ) from None
        except httpx.RequestError:
            provider_wait_ms = (time.perf_counter() - provider_wait_started_at) * 1000
            log_completion(status=None, error_code="NETWORK")
            raise GeoapifyPlacesError(
                "Could not reach the Geoapify Places service.", code="NETWORK"
            ) from None

        if not 200 <= response.status_code < 300:
            status = response.status_code
            log_completion(status=status, error_code="HTTP_ERROR")
            if status in (401, 403):
                raise GeoapifyPlacesError(
                    f"Geoapify Places authentication failed (HTTP {status}).",
                    code="AUTHENTICATION",
                    upstream_status=status,
                ) from None
            if status == 429:
                raise GeoapifyPlacesError(
                    "Geoapify Places rate limit reached (HTTP 429).",
                    code="RATE_LIMIT",
                    upstream_status=status,
                ) from None
            if status >= 500:
                raise GeoapifyPlacesError(
                    f"Geoapify Places server error (HTTP {status}).",
                    code="SERVER_ERROR",
                    upstream_status=status,
                ) from None
            raise GeoapifyPlacesError(
                f"Geoapify Places request failed (HTTP {status}).",
                code="HTTP_ERROR",
                upstream_status=status,
            ) from None

        json_parse_started_at = time.perf_counter()
        try:
            data = response.json()
            json_parse_ms = (time.perf_counter() - json_parse_started_at) * 1000
        except (ValueError, httpx.DecodingError):
            json_parse_ms = (time.perf_counter() - json_parse_started_at) * 1000
            log_completion(status=response.status_code, error_code="INVALID_RESPONSE")
            raise GeoapifyPlacesError(
                "Geoapify Places returned invalid JSON.", code="INVALID_RESPONSE"
            ) from None

        features = data.get("features") if isinstance(data, dict) else None
        feature_count = len(features) if isinstance(features, list) else None
        normalization_started_at = time.perf_counter()
        try:
            results = self._normalize_response(data, selected_categories)
        except GeoapifyPlacesError as exc:
            normalization_ms = (time.perf_counter() - normalization_started_at) * 1000
            log_completion(
                status=response.status_code,
                feature_count=feature_count,
                error_code=exc.code,
            )
            raise
        normalization_ms = (time.perf_counter() - normalization_started_at) * 1000
        log_completion(
            status=response.status_code,
            feature_count=feature_count,
            normalized_feature_count=len(results),
        )
        return results

    async def search_along_route(
        self,
        categories: Iterable[str],
        *,
        route_geometry: dict[str, Any],
        corridor_meters: float,
        limit: int | None = None,
        request_id: str | None = None,
    ) -> list[GeoapifyPlaceResult]:
        """Search real Geoapify POIs inside a buffer around a selected route."""
        if not self._api_key:
            raise GeoapifyPlacesError(
                "Geoapify Places API key is not configured.", code="MISSING_API_KEY"
            )

        selected_categories = tuple(dict.fromkeys(
            category for category in categories if category in SUPPORTED_UI_CATEGORIES
        ))
        if not selected_categories:
            raise ValueError("At least one supported POI category is required")
        normalized_geometry = parse_geoapify_route_geometry(route_geometry)
        if (
            isinstance(corridor_meters, bool)
            or not isinstance(corridor_meters, (int, float))
            or not math.isfinite(float(corridor_meters))
            or not 0 < float(corridor_meters) <= MAX_ROUTE_BUFFER_METERS
        ):
            raise ValueError(
                f"corridor_meters must be greater than 0 and no more than {MAX_ROUTE_BUFFER_METERS}"
            )
        bounded_corridor_meters = float(corridor_meters)
        requested_limit = self._result_limit if limit is None else limit
        if not isinstance(requested_limit, int) or isinstance(requested_limit, bool) or requested_limit < 1:
            raise ValueError("limit must be a positive integer")
        bounded_limit = min(requested_limit, self._result_limit, MAX_RESULT_LIMIT)
        geoapify_categories = tuple(dict.fromkeys(
            category
            for ui_category in selected_categories
            for category in GEOAPIFY_CATEGORY_MAPPING[ui_category]
        ))
        params = {"lang": "en", "limit": bounded_limit}
        body = {
            "categories": list(geoapify_categories),
            "filter": {
                "type": "polyline",
                "geometry": normalized_geometry,
                "buffer": bounded_corridor_meters,
            },
        }

        self._api_request_count += 1
        api_request_number = self._api_request_count
        request_started_at = time.perf_counter()
        provider_wait_ms = None
        json_parse_ms = None
        normalization_ms = None

        def log_completion(
            *,
            status: int | None,
            feature_count: int | None = None,
            normalized_feature_count: int | None = None,
            error_code: str | None = None,
        ) -> None:
            logger.info(
                "[POI] Geoapify route-corridor call completed %s",
                {
                    "request_id": request_id,
                    "provider_api_request_number": api_request_number,
                    "geoapify_api_calls_per_search": 1,
                    "selected_categories": selected_categories,
                    "route_vertex_count": len(normalized_geometry["coordinates"]),
                    "corridor_meters": bounded_corridor_meters,
                    "category_filter_count": len(geoapify_categories),
                    "result_limit": bounded_limit,
                    "status": status,
                    "feature_count": feature_count,
                    "normalized_feature_count": normalized_feature_count,
                    "provider_wait_ms": round(provider_wait_ms, 2) if provider_wait_ms is not None else None,
                    "json_parse_ms": round(json_parse_ms, 2) if json_parse_ms is not None else None,
                    "normalization_ms": round(normalization_ms, 2) if normalization_ms is not None else None,
                    "elapsed_ms": round((time.perf_counter() - request_started_at) * 1000, 2),
                    "error_code": error_code,
                },
            )

        provider_wait_started_at = time.perf_counter()
        try:
            response = await self._client.post(
                GEOAPIFY_PLACES_URL,
                params=params,
                json=body,
                headers={"x-api-key": self._api_key},
                timeout=self._timeout,
            )
            provider_wait_ms = (time.perf_counter() - provider_wait_started_at) * 1000
        except httpx.TimeoutException:
            provider_wait_ms = (time.perf_counter() - provider_wait_started_at) * 1000
            log_completion(status=None, error_code="TIMEOUT")
            raise GeoapifyPlacesError(
                "Geoapify Places request timed out.", code="TIMEOUT"
            ) from None
        except httpx.RequestError:
            provider_wait_ms = (time.perf_counter() - provider_wait_started_at) * 1000
            log_completion(status=None, error_code="NETWORK")
            raise GeoapifyPlacesError(
                "Could not reach the Geoapify Places service.", code="NETWORK"
            ) from None

        if not 200 <= response.status_code < 300:
            status = response.status_code
            log_completion(status=status, error_code="HTTP_ERROR")
            if status in (401, 403):
                raise GeoapifyPlacesError(
                    f"Geoapify Places authentication failed (HTTP {status}).",
                    code="AUTHENTICATION",
                    upstream_status=status,
                ) from None
            if status == 429:
                raise GeoapifyPlacesError(
                    "Geoapify Places rate limit reached (HTTP 429).",
                    code="RATE_LIMIT",
                    upstream_status=status,
                ) from None
            if status >= 500:
                raise GeoapifyPlacesError(
                    f"Geoapify Places server error (HTTP {status}).",
                    code="SERVER_ERROR",
                    upstream_status=status,
                ) from None
            raise GeoapifyPlacesError(
                f"Geoapify Places request failed (HTTP {status}).",
                code="HTTP_ERROR",
                upstream_status=status,
            ) from None

        json_parse_started_at = time.perf_counter()
        try:
            data = response.json()
            json_parse_ms = (time.perf_counter() - json_parse_started_at) * 1000
        except (ValueError, httpx.DecodingError):
            json_parse_ms = (time.perf_counter() - json_parse_started_at) * 1000
            log_completion(status=response.status_code, error_code="INVALID_RESPONSE")
            raise GeoapifyPlacesError(
                "Geoapify Places returned invalid JSON.", code="INVALID_RESPONSE"
            ) from None

        features = data.get("features") if isinstance(data, dict) else None
        feature_count = len(features) if isinstance(features, list) else None
        normalization_started_at = time.perf_counter()
        try:
            results = self._normalize_response(data, selected_categories)
        except GeoapifyPlacesError as exc:
            normalization_ms = (time.perf_counter() - normalization_started_at) * 1000
            log_completion(
                status=response.status_code,
                feature_count=feature_count,
                error_code=exc.code,
            )
            raise
        normalization_ms = (time.perf_counter() - normalization_started_at) * 1000
        log_completion(
            status=response.status_code,
            feature_count=feature_count,
            normalized_feature_count=len(results),
        )
        return results

    @staticmethod
    def _normalize_response(
        data: Any,
        selected_categories: tuple[str, ...],
    ) -> list[GeoapifyPlaceResult]:
        if not isinstance(data, dict) or not isinstance(data.get("features"), list):
            raise GeoapifyPlacesError(
                "Geoapify Places returned an invalid feature collection.",
                code="INVALID_RESPONSE",
            )

        results: list[GeoapifyPlaceResult] = []
        for feature in data["features"]:
            if not isinstance(feature, dict):
                continue
            properties = feature.get("properties")
            geometry = feature.get("geometry")
            if not isinstance(properties, dict) or not isinstance(geometry, dict):
                continue
            if geometry.get("type") != "Point":
                continue
            coordinates = geometry.get("coordinates")
            if (
                not isinstance(coordinates, list)
                or len(coordinates) < 2
                or any(
                    isinstance(value, bool) or not isinstance(value, (int, float))
                    for value in coordinates[:2]
                )
            ):
                continue
            try:
                longitude, latitude = (float(value) for value in coordinates[:2])
            except (OverflowError, ValueError):
                continue
            if (
                not math.isfinite(longitude)
                or not math.isfinite(latitude)
                or not -180 <= longitude <= 180
                or not -90 <= latitude <= 90
            ):
                continue

            name = properties.get("name")
            place_id = properties.get("place_id")
            feature_categories = properties.get("categories")
            if (
                not isinstance(name, str)
                or not name.strip()
                or not isinstance(place_id, str)
                or not place_id.strip()
                or not isinstance(feature_categories, list)
            ):
                continue
            category_match = _category_for_feature(feature_categories, selected_categories)
            if category_match is None:
                continue
            ui_category, geoapify_category = category_match
            address = properties.get("formatted")
            if not isinstance(address, str) or not address.strip():
                address_parts = [
                    value.strip()
                    for value in (properties.get("address_line1"), properties.get("address_line2"))
                    if isinstance(value, str) and value.strip()
                ]
                address = ", ".join(dict.fromkeys(address_parts)) or None
            else:
                address = address.strip()

            normalized_place_id = place_id.strip()
            results.append(GeoapifyPlaceResult(
                id=f"geoapify-{normalized_place_id}",
                name=name.strip(),
                category=ui_category,
                latitude=float(latitude),
                longitude=float(longitude),
                position=(float(latitude), float(longitude)),
                address=address,
                photo_url=None,
                source="geoapify",
                geoapify_place_id=normalized_place_id,
                geoapify_category=geoapify_category,
            ))
        return results

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
