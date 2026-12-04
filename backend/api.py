"""PredictRoute v1 — FastAPI backend.

Thin orchestration layer over validated core components:

    API request  (lat/lon + departure datetime)
      → snap to graph nodes (400 m radius, SCC check)
      → predict_snapshot   (CatBoost congestion ratios)
      → TomTom live traffic (hybrid override where available)
      → join + weight      (edge weight_seconds)
      → dijkstra           (shortest weighted path)
      → RouteResult        (metrics + path)
      → JSON response

No ML or routing logic is reimplemented here.
TomTom integration is an adapter layer — CatBoost remains the primary
prediction source; TomTom provides supplementary live ratios where available.
"""
from __future__ import annotations

import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from pydantic import field_validator, model_validator
from typing import Literal, Optional as Opt
import math

# Load .env from backend/ directory (must happen before TomTomClient init)
_backend_dir = Path(__file__).resolve().parent
load_dotenv(_backend_dir / ".env")

# ── Locked constants (must match route.py / predict_snapshot.py) ──
SNAP_RADIUS_M = 400.0
DEST_FALLBACK_RADIUS_M = 600.0
TOMTOM_MAX_QUERIES_PER_ROUTE = 80
TOMTOM_ROUTE_QUERY_BUDGET_SECONDS = 4.0
DEFAULT_TOMTOM_REQUESTS_PER_SECOND = 5.0

# ── Lazy-loaded singletons ───────────────────────────────────────
_graph = None
_stack = None
_tomtom_client = None
_road_geometry_store = None
_segment_midpoints: dict[int, tuple[float, float]] = {}
_artifact_validation_reports: dict[Path, Any] = {}
_poi_backend_request_count = 0
_logger = logging.getLogger(__name__)


class TimedRouteJSONResponse(JSONResponse):
    """Measure route JSON encoding without changing the response contract."""

    def render(self, content: Any) -> bytes:
        started = time.perf_counter()
        body = super().render(content)
        _logger.info(
            "[/route] response_serialization=%.3fs bytes=%d",
            time.perf_counter() - started,
            len(body),
        )
        return body


# ── TomTom client factory (overridable in tests) ───────────────────
_tomtom_client_factory: Optional[Callable[[], "TomTomClient"]] = None


def _create_tomtom_client():
    """Create the TomTom client used at application startup.

    Tests may override the factory via ``api_mod._tomtom_client_factory``
    to inject a fake client that prevents real network requests.
    """
    if _tomtom_client_factory is not None:
        return _tomtom_client_factory()
    from backend.tomtom import TomTomClient
    return TomTomClient()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Validate artifacts, then load graph + model + clients at startup."""
    global _graph, _stack, _tomtom_client, _road_geometry_store, _segment_midpoints
    from backend.artifact_paths import resolve_artifact_root
    from backend.artifact_validation import validate_artifacts
    from backend.road_geometry import (
        GEOMETRY_SIDECAR_RELATIVE_PATH,
        RoadGeometryStore,
    )
    from backend.route import load_graph
    from backend.predict_snapshot import ServingStack

    try:
        startup_started = time.perf_counter()
        artifact_root = resolve_artifact_root()
        if artifact_root not in _artifact_validation_reports:
            report = validate_artifacts(artifact_root)
            _artifact_validation_reports[artifact_root] = report
            for missing_path in report.optional_missing:
                print(
                    "Optional replay artifact missing: "
                    f"{missing_path}; forecast serving will continue, replay mode will not."
                )
            for issue in report.optional_issues:
                print(f"Optional artifact validation warning: {issue}")

        graph_load_started = time.perf_counter()
        _graph = load_graph()
        graph_load_seconds = time.perf_counter() - graph_load_started
        _road_geometry_store = RoadGeometryStore(
            artifact_root / GEOMETRY_SIDECAR_RELATIVE_PATH
        )
        model_load_started = time.perf_counter()
        _stack = ServingStack()
        model_load_wall_seconds = time.perf_counter() - model_load_started
        _tomtom_client = _create_tomtom_client()

        # Precompute segment midpoints for TomTom queries
        _segment_midpoints = _build_segment_midpoints(_graph)

        if _tomtom_client.available:
            print("TomTom live traffic: ENABLED (API key configured)")
        else:
            print("TomTom live traffic: DISABLED (no API key — using historical fallback)")
        _logger.info(
            "[startup] graph_load=%.3fs model_load=%.3fs (stack=%.3fs) total=%.3fs",
            graph_load_seconds,
            model_load_wall_seconds,
            getattr(_stack, "load_seconds", model_load_wall_seconds),
            time.perf_counter() - startup_started,
        )
        yield
    finally:
        await _shutdown_provider()

def _build_segment_midpoints(graph) -> dict[int, tuple[float, float]]:
    """Precompute midpoints for each unique segment.

    Each midpoint is (lat, lon) computed from the first edge's endpoints.
    Used for TomTom Flow API queries.
    """
    import pandas as pd

    edges = graph.edges_df
    # Get first edge per unique segment_id
    first_edges = edges.groupby("segment_id").first().reset_index()

    midpoints = {}
    for _, row in first_edges.iterrows():
        seg_id = int(row["segment_id"])
        from_node = int(row["from_node"])
        to_node = int(row["to_node"])

        from_coord = graph.nodes.get(from_node)
        to_coord = graph.nodes.get(to_node)

        if from_coord and to_coord:
            # from_coord and to_coord are (lon, lat)
            mid_lon = (from_coord[0] + to_coord[0]) / 2
            mid_lat = (from_coord[1] + to_coord[1]) / 2
            midpoints[seg_id] = (mid_lat, mid_lon)

    return midpoints


def _snapshot_segment_ids(snapshot) -> set[int]:
    segment_ids: set[int] = set()
    column = "segmentId" if "segmentId" in snapshot.columns else "segment_id"
    for raw_segment_id in snapshot[column].tolist():
        if isinstance(raw_segment_id, (bool, np.bool_)):
            continue
        try:
            segment_id = int(raw_segment_id)
        except (TypeError, ValueError, OverflowError):
            continue
        if segment_id == raw_segment_id:
            segment_ids.add(segment_id)
    return segment_ids


def _route_candidate_segment_ids(route_options, valid_segment_ids: set[int]) -> list[int]:
    """Collect route-relevant traffic IDs in round-robin alternative order."""
    per_route: list[list[int]] = []
    for option in route_options:
        route_ids: list[int] = []
        seen_on_route: set[int] = set()
        for edge in getattr(option, "path", ()):
            if not isinstance(edge, dict):
                continue
            raw_segment_id = (
                edge.get("parent_segment_id")
                if edge.get("edge_type") == "synthetic_reverse"
                else edge.get("segmentId")
            )
            if isinstance(raw_segment_id, (bool, np.bool_)):
                continue
            try:
                segment_id = int(raw_segment_id)
            except (TypeError, ValueError, OverflowError):
                continue
            if segment_id in valid_segment_ids and segment_id not in seen_on_route:
                route_ids.append(segment_id)
                seen_on_route.add(segment_id)
        per_route.append(route_ids)

    ordered: list[int] = []
    seen: set[int] = set()
    for position in range(max((len(route_ids) for route_ids in per_route), default=0)):
        for route_ids in per_route:
            if position < len(route_ids) and route_ids[position] not in seen:
                ordered.append(route_ids[position])
                seen.add(route_ids[position])
    return ordered


def _tomtom_route_query_limit(tomtom) -> int:
    """Bound live queries to a four-second budget at the configured request rate."""
    requests_per_second = getattr(
        tomtom,
        "requests_per_second",
        DEFAULT_TOMTOM_REQUESTS_PER_SECOND,
    )
    if (
        isinstance(requests_per_second, bool)
        or not isinstance(requests_per_second, (int, float, np.number))
        or not math.isfinite(float(requests_per_second))
        or float(requests_per_second) <= 0
    ):
        requests_per_second = DEFAULT_TOMTOM_REQUESTS_PER_SECOND
    budget = math.floor(float(requests_per_second) * TOMTOM_ROUTE_QUERY_BUDGET_SECONDS)
    return min(TOMTOM_MAX_QUERIES_PER_ROUTE, max(1, budget))


# ── App ───────────────────────────────────────────────────────────
app = FastAPI(
    title="PredictRoute API",
    version="0.1.0",
    description="Delhi congestion-aware routing API (v1).",
    lifespan=_lifespan,
)


def _sanitize_validation_data(value: Any) -> Any:
    """Return a copy with non-finite floats represented as JSON strings."""
    if isinstance(value, float) and not math.isfinite(value):
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        return {key: _sanitize_validation_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_validation_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_validation_data(item) for item in value)
    return value


@app.exception_handler(RequestValidationError)
async def _request_validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Return safe validation details without echoing submitted values."""
    errors = _sanitize_validation_data(exc.errors())
    for error in errors:
        error.pop("input", None)

    return JSONResponse(
        status_code=422,
        content={"detail": jsonable_encoder(errors)},
    )

# ── CORS (configurable origins) ──────────────────────────────────
import os as _os

_CORS_ORIGINS = _os.environ.get(
    "PREDICTROUTE_CORS_ORIGINS",
    "http://localhost:8000,http://127.0.0.1:8000",
).split(",")

class _RouteTimingMiddleware:
    """Log end-to-end backend and pre-send serialization time for route calls."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope.get("type") != "http"
            or scope.get("method") != "POST"
            or scope.get("path") != "/route"
        ):
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        response_started = None
        response_body: list[bytes] = []

        async def timed_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = time.perf_counter()
            if message.get("type") == "http.response.body":
                response_body.append(message.get("body", b""))
            await send(message)
            if (
                message.get("type") == "http.response.body"
                and not message.get("more_body", False)
            ):
                finished = time.perf_counter()
                endpoint_seconds = None
                try:
                    payload = json.loads(b"".join(response_body))
                    raw_endpoint_seconds = payload.get("request_time_seconds")
                    if isinstance(raw_endpoint_seconds, (int, float)):
                        endpoint_seconds = float(raw_endpoint_seconds)
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
                serialization_seconds = None
                if response_started is not None and endpoint_seconds is not None:
                    serialization_seconds = max(
                        0.0,
                        response_started - started - endpoint_seconds,
                    )
                _logger.info(
                    "[/route] ASGI total=%.3fs endpoint=%.3fs "
                    "serialization_pre_send=%s response_send=%.3fs",
                    finished - started,
                    endpoint_seconds if endpoint_seconds is not None else float("nan"),
                    f"{serialization_seconds:.3f}s"
                    if serialization_seconds is not None else "unavailable",
                    finished - response_started if response_started is not None else 0.0,
                )

        await self.app(scope, receive, timed_send)


app.add_middleware(_RouteTimingMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# ── Place search providers (lazy singletons) ─────────────────────
from backend.places import PhotonProvider, PhotonProviderError, PhotonTimeoutError, parse_photon_bbox
from backend.geoapify_places import (
    DEFAULT_RESULT_LIMIT as GEOAPIFY_DEFAULT_RESULT_LIMIT,
    MAX_RESULT_LIMIT as GEOAPIFY_MAX_RESULT_LIMIT,
    MAX_ROUTE_BUFFER_METERS as GEOAPIFY_MAX_ROUTE_BUFFER_METERS,
    SUPPORTED_UI_CATEGORIES,
    GeoapifyPlacesError as RouteGeoapifyPlacesError,
    GeoapifyPlacesProvider as RouteGeoapifyPlacesProvider,
    parse_geoapify_bbox,
    parse_geoapify_route_geometry,
)
from backend.poi import (
    GeoapifyNotConfiguredError,
    GeoapifyPlacesProvider,
    GeoapifyProviderError,
    GeoapifyTimeoutError,
    CATEGORY_LABELS,
    DEFAULT_LIMIT as DEFAULT_POI_LIMIT,
    MAX_LIMIT as MAX_POI_LIMIT,
)

class RoutePoiSearchRequest(BaseModel):
    categories: list[str] = Field(..., min_length=1, max_length=len(SUPPORTED_UI_CATEGORIES))
    route_geometry: dict[str, Any]
    corridor_meters: float = Field(
        500.0,
        gt=0,
        le=GEOAPIFY_MAX_ROUTE_BUFFER_METERS,
        allow_inf_nan=False,
        description="Search buffer in metres on either side of the selected road route",
    )
    limit: int = Field(
        GEOAPIFY_DEFAULT_RESULT_LIMIT,
        ge=1,
        le=GEOAPIFY_MAX_RESULT_LIMIT,
    )

    @field_validator("categories")
    @classmethod
    def validate_route_poi_categories(cls, categories: list[str]) -> list[str]:
        selected_categories = list(dict.fromkeys(categories))
        if not selected_categories or any(
            category not in SUPPORTED_UI_CATEGORIES for category in selected_categories
        ):
            raise ValueError("Unsupported nearby place category")
        return selected_categories

    @field_validator("corridor_meters", mode="before")
    @classmethod
    def reject_boolean_route_poi_corridor(cls, corridor_meters: Any) -> Any:
        if isinstance(corridor_meters, bool):
            raise ValueError("corridor_meters must be numeric metres")
        return corridor_meters

    @field_validator("route_geometry")
    @classmethod
    def validate_route_poi_geometry(cls, route_geometry: dict[str, Any]) -> dict[str, Any]:
        try:
            return parse_geoapify_route_geometry(route_geometry)
        except ValueError as exc:
            raise ValueError(str(exc)) from None


_provider: PhotonProvider | None = None
_geoapify_provider: RouteGeoapifyPlacesProvider | None = None
_poi_provider: GeoapifyPlacesProvider | None = None


def _get_provider() -> PhotonProvider:
    global _provider
    if _provider is None:
        _provider = PhotonProvider()
    return _provider


def _get_poi_provider() -> GeoapifyPlacesProvider:
    global _poi_provider
    if _poi_provider is None:
        _poi_provider = GeoapifyPlacesProvider()
    return _poi_provider

def _configured_geoapify_limit() -> int:
    raw_limit = _os.environ.get("GEOAPIFY_POI_LIMIT", str(GEOAPIFY_DEFAULT_RESULT_LIMIT))
    try:
        configured_limit = int(raw_limit)
    except (TypeError, ValueError):
        configured_limit = GEOAPIFY_DEFAULT_RESULT_LIMIT
    return min(GEOAPIFY_MAX_RESULT_LIMIT, max(1, configured_limit))


def _get_geoapify_provider() -> RouteGeoapifyPlacesProvider:
    global _geoapify_provider
    if _geoapify_provider is None:
        _geoapify_provider = RouteGeoapifyPlacesProvider(
            api_key=_os.environ.get("GEOAPIFY_API_KEY"),
            result_limit=_configured_geoapify_limit(),
        )
    return _geoapify_provider


async def _shutdown_provider():
    global _tomtom_client, _road_geometry_store, _provider, _geoapify_provider, _poi_provider
    tomtom, geometry, photon, legacy_poi, geoapify = (
        _tomtom_client, _road_geometry_store, _provider, _poi_provider, _geoapify_provider
    )
    _tomtom_client = None
    _road_geometry_store = None
    _provider = None
    _poi_provider = None
    _geoapify_provider = None
    for client in (tomtom, geometry, photon, legacy_poi):
        if client is None:
            continue
        try:
            client.close()
        except Exception:
            _logger.exception("Unable to close %s during shutdown", type(client).__name__)
    if geoapify is not None:
        try:
            await geoapify.aclose()
        except Exception:
            _logger.exception("Unable to close Geoapify Places provider during shutdown")

# ── Static files (frontend) ─────────────────────────────────────
_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


def _get_graph():
    if _graph is None:
        raise HTTPException(status_code=503, detail="Graph artifacts not loaded")
    return _graph


def _get_stack():
    if _stack is None:
        raise HTTPException(status_code=503, detail="Model artifacts not loaded")
    return _stack


# ── GET /api/places ──────────────────────────────────────────────
@app.get("/api/places")
def search_places(
    q: str = Query(..., min_length=1, max_length=200, description="Search query"),
    lat: float | None = Query(None, ge=-90, le=90, description="Latitude bias"),
    lon: float | None = Query(None, ge=-180, le=180, description="Longitude bias"),
    bbox: str | None = Query(None, description="Photon bbox: minLon,minLat,maxLon,maxLat"),
    limit: int = Query(5, ge=1, le=10, description="Max results"),
):
    q = q.strip()
    if not q:
        raise HTTPException(status_code=422, detail="Query must not be empty or whitespace")

    try:
        search_bbox = parse_photon_bbox(bbox)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    provider = _get_provider()
    try:
        results = provider.search(q, lat=lat, lon=lon, limit=limit, bbox=search_bbox)
    except PhotonTimeoutError as exc:
        raise HTTPException(status_code=504, detail="Place search provider timed out.") from exc
    except PhotonProviderError as exc:
        raise HTTPException(status_code=502, detail=f"Provider error: {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Provider error: {exc}") from exc

    return {
        "query": q,
        "count": len(results),
        "results": [
            {
                "name": r.name,
                "latitude": r.latitude,
                "longitude": r.longitude,
                "display_name": r.display_name,
                "place_type": r.place_type,
                "osm_type": r.osm_type,
            }
            for r in results
        ],
    }


@app.get("/api/pois")
async def discover_pois(
    request: Request,
    categories: str = Query(..., min_length=1, description="Comma-separated nearby POI categories"),
    bbox: str = Query(..., description="Visible map bbox: minLon,minLat,maxLon,maxLat"),
    limit: int = Query(GEOAPIFY_DEFAULT_RESULT_LIMIT, ge=1, le=GEOAPIFY_MAX_RESULT_LIMIT),
):
    selected_categories = tuple(dict.fromkeys(
        category.strip() for category in categories.split(",") if category.strip()
    ))
    if not selected_categories or any(
        category not in SUPPORTED_UI_CATEGORIES for category in selected_categories
    ):
        raise HTTPException(status_code=422, detail="Unsupported nearby place category")

    try:
        search_bbox = parse_geoapify_bbox(bbox)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    global _poi_backend_request_count
    _poi_backend_request_count += 1
    backend_request_number = _poi_backend_request_count
    raw_request_id = request.headers.get("x-poi-request-id", "")
    request_id = (
        raw_request_id
        if 0 < len(raw_request_id) <= 80
        and all(character.isascii() and (character.isalnum() or character in "-_.:") for character in raw_request_id)
        else None
    )
    started_at = time.perf_counter()
    _logger.info(
        "[POI] Backend request started %s",
        {
            "request_id": request_id,
            "backend_request_number": backend_request_number,
            "selected_categories": selected_categories,
            "bbox": search_bbox,
            "result_limit": limit,
            "geoapify_api_calls_planned": 1,
        },
    )
    provider = _get_geoapify_provider()
    try:
        results = await provider.search(
            selected_categories,
            bbox=search_bbox,
            limit=limit,
            request_id=request_id,
        )
    except RouteGeoapifyPlacesError as exc:
        status_code = {
            "MISSING_API_KEY": 503,
            "AUTHENTICATION": 502,
            "RATE_LIMIT": 429,
            "SERVER_ERROR": 502,
            "TIMEOUT": 504,
            "NETWORK": 503,
            "INVALID_RESPONSE": 502,
            "HTTP_ERROR": 502,
        }.get(exc.code, 502)
        _logger.info(
            "[POI] Backend request completed %s",
            {
                "request_id": request_id,
                "backend_request_number": backend_request_number,
                "status": status_code,
                "geoapify_api_calls": 0 if exc.code == "MISSING_API_KEY" else 1,
                "feature_count": None,
                "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 2),
                "error_code": exc.code,
            },
        )
        raise HTTPException(status_code=status_code, detail=str(exc)) from None

    _logger.info(
        "[POI] Backend request completed %s",
        {
            "request_id": request_id,
            "backend_request_number": backend_request_number,
            "status": 200,
            "geoapify_api_calls": 1,
            "feature_count": len(results),
            "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 2),
            "error_code": None,
        },
    )
    return {"count": len(results), "results": [result.as_api_result() for result in results]}


@app.post("/api/pois/route")
async def discover_pois_along_route(
    request: Request,
    payload: RoutePoiSearchRequest,
):
    """Find Geoapify places inside a metric corridor around a road route."""
    global _poi_backend_request_count
    _poi_backend_request_count += 1
    backend_request_number = _poi_backend_request_count
    raw_request_id = request.headers.get("x-poi-request-id", "")
    request_id = (
        raw_request_id
        if 0 < len(raw_request_id) <= 80
        and all(character.isascii() and (character.isalnum() or character in "-_.:") for character in raw_request_id)
        else None
    )
    started_at = time.perf_counter()
    _logger.info(
        "[POI] Route-corridor backend request started %s",
        {
            "request_id": request_id,
            "backend_request_number": backend_request_number,
            "selected_categories": tuple(payload.categories),
            "route_vertex_count": len(payload.route_geometry["coordinates"]),
            "corridor_meters": payload.corridor_meters,
            "result_limit": payload.limit,
            "geoapify_api_calls_planned": 1,
        },
    )
    provider = _get_geoapify_provider()
    try:
        results = await provider.search_along_route(
            payload.categories,
            route_geometry=payload.route_geometry,
            corridor_meters=payload.corridor_meters,
            limit=payload.limit,
            request_id=request_id,
        )
    except RouteGeoapifyPlacesError as exc:
        status_code = {
            "MISSING_API_KEY": 503,
            "AUTHENTICATION": 502,
            "RATE_LIMIT": 429,
            "SERVER_ERROR": 502,
            "TIMEOUT": 504,
            "NETWORK": 503,
            "INVALID_RESPONSE": 502,
            "HTTP_ERROR": 502,
        }.get(exc.code, 502)
        _logger.info(
            "[POI] Route-corridor backend request completed %s",
            {
                "request_id": request_id,
                "backend_request_number": backend_request_number,
                "status": status_code,
                "geoapify_api_calls": 0 if exc.code == "MISSING_API_KEY" else 1,
                "feature_count": None,
                "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 2),
                "error_code": exc.code,
            },
        )
        raise HTTPException(status_code=status_code, detail=str(exc)) from None

    _logger.info(
        "[POI] Route-corridor backend request completed %s",
        {
            "request_id": request_id,
            "backend_request_number": backend_request_number,
            "status": 200,
            "geoapify_api_calls": 1,
            "feature_count": len(results),
            "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 2),
            "error_code": None,
        },
    )
    return {"count": len(results), "results": [result.as_api_result() for result in results]}


# ── GET /api/nearby — bounded Geoapify viewport discovery ─────────
@app.get("/api/nearby")
def search_nearby(
    category: Literal["shops", "hospitals", "markets", "parking"] = Query(...),
    west: float = Query(..., ge=-180, le=180),
    south: float = Query(..., ge=-90, le=90),
    east: float = Query(..., ge=-180, le=180),
    north: float = Query(..., ge=-90, le=90),
    limit: int = Query(DEFAULT_POI_LIMIT, ge=1, le=MAX_POI_LIMIT),
):
    provider = _get_poi_provider()
    if not provider.available:
        raise HTTPException(status_code=503, detail="Nearby POI discovery is not configured.")
    try:
        results = provider.search(
            category, west=west, south=south, east=east, north=north, limit=limit
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except GeoapifyNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except GeoapifyTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except GeoapifyProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "category": category,
        "category_label": CATEGORY_LABELS[category],
        "count": len(results),
        "results": [
            {
                "id": place.id,
                "name": place.name,
                "latitude": place.latitude,
                "longitude": place.longitude,
                "category": place.category,
                "category_label": place.category_label,
                "categories": list(place.categories),
                "display_name": place.display_name,
                "phone": place.phone,
                "website": place.website,
                "opening_hours": place.opening_hours,
                "source": "Geoapify",
            }
            for place in results
        ],
    }

# ── Vehicle profile for energy estimation ────────────────────────
# Pydantic v2 model — optional nested field on RouteRequest.
# Does NOT import from backend.energy; the API layer extracts primitives.
class Vehicle(BaseModel):
    """Vehicle profile for energy estimation.

    Extra validation is also performed in backend.energy.calculate_energy()
    using the same primitive arguments, so the two layers are independent.
    """

    category: Literal["car", "motorcycle", "scooter"] = Field(
        ..., description="Vehicle category label"
    )
    energy_type: Literal["petrol", "diesel", "cng", "electric"] = Field(
        ..., description="Fuel/energy type"
    )
    efficiency: float = Field(
        ..., description="User-provided efficiency. km/L for petrol/diesel, "
        "km/kg for CNG, kWh/100km for electric"
    )
    energy_price: float = Field(
        ..., description="Price per actual consumption unit in INR. Zero allowed."
    )
    battery_capacity_kwh: Opt[float] = Field(
        None, description="EV battery capacity kWh (for % consumed calc). "
        "Required for EV, forbidden for non-EV."
    )

    # ----- Field validators (Pydantic v2) -----

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str) -> str:
        if v not in ("car", "motorcycle", "scooter"):
            raise ValueError("category must be one of: car, motorcycle, scooter")
        return v

    @field_validator("efficiency", "energy_price", "battery_capacity_kwh", mode="before")
    @classmethod
    def reject_boolean_numeric_values(cls, value: Any) -> Any:
        if isinstance(value, (bool, np.bool_)):
            raise ValueError("Numeric vehicle fields must not be booleans")
        return value

    @field_validator("efficiency")
    @classmethod
    def validate_efficiency(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("efficiency must be finite")
        if v <= 0:
            raise ValueError("efficiency must be greater than zero")
        return v

    @field_validator("energy_price")
    @classmethod
    def validate_energy_price(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("energy_price must be finite")
        if v < 0:
            raise ValueError("energy_price must be greater than or equal to zero")
        return v

    @field_validator("battery_capacity_kwh")
    @classmethod
    def validate_battery_capacity(cls, v: float, info) -> Opt[float]:
        energy_type = info.data.get("energy_type") if info.data else None
        if v is not None:
            if energy_type != "electric":
                raise ValueError("battery_capacity_kwh can only be supplied for electric vehicles")
            if not math.isfinite(v) or v <= 0:
                raise ValueError(
                    "battery_capacity_kwh must be finite and greater than zero "
                    "for electric vehicles"
                )
        return v

    # ----- Cross-field validator (Pydantic v2) -----

    @model_validator(mode="after")
    def check_battery_consistency(self) -> "Vehicle":
        """Ensure battery_capacity_kwh is supplied only for electric vehicles."""
        if self.battery_capacity_kwh is not None and self.energy_type != "electric":
            raise ValueError("battery_capacity_kwh can only be supplied for electric vehicles")
        if self.energy_type == "electric" and self.battery_capacity_kwh is None:
            raise ValueError("battery_capacity_kwh is required for electric vehicles")
        return self


# ── Request / Response models ────────────────────────────────────
class RouteRequest(BaseModel):
    origin_lat: float = Field(..., ge=-90, le=90, description="Origin latitude")
    origin_lon: float = Field(..., ge=-180, le=180, description="Origin longitude")
    dest_lat: float = Field(..., ge=-90, le=90, description="Destination latitude")
    dest_lon: float = Field(..., ge=-180, le=180, description="Destination longitude")
    departure_datetime: str = Field(
        ...,
        description="Naive IST datetime on the hour, e.g. '2024-08-27 08:00'",
    )
    mode: Optional[str] = Field(
        None,
        description="Prediction mode: 'replay' (2024-08-11..30) or 'forecast' (>=2024-08-31). "
                    "Auto-resolved from date if omitted.",
    )
    travel_mode: Literal["car", "motorcycle", "bus", "bicycle", "walking"] = Field(
        "car",
        description="Selected planner travel mode. Only car and motorcycle have energy defaults.",
    )
    energy_type: Literal["petrol", "diesel", "electric"] = Field(
        "petrol",
        description="Selected energy type for backend-provided estimate defaults.",
    )
    vehicle: Opt[Vehicle] = Field(
        None,
        description=(
            "Deprecated compatibility override for older API clients. The planner "
            "uses backend-provided defaults and does not send this field."
        ),
    )

    @field_validator(
        "origin_lat", "origin_lon", "dest_lat", "dest_lon", mode="before"
    )
    @classmethod
    def validate_coordinates_finite(cls, value: Any) -> Any:
        # Booleans coerce to 0/1 in Python but are not valid geographic input.
        if isinstance(value, (bool, np.bool_)):
            raise ValueError("Coordinates must be numeric values, not booleans")
        # Check values that can be represented as floats without replacing the
        # original input; Pydantic remains responsible for normal coercion and
        # type errors, followed by the geographic range constraints.
        try:
            numeric_value = float(value)
        except (TypeError, ValueError, OverflowError):
            return value
        if not math.isfinite(numeric_value):
            raise ValueError("Coordinates must be finite numbers")
        return value


# ── Coordinate snapping ─────────────────────────────────────────
def _find_nearest_node(
    lat: float,
    lon: float,
    graph,
    candidate_nodes=None,
) -> tuple[int, float]:
    """Vectorised haversine snap — returns (node_id, distance_m).

    The nodes dict stores ``node_id -> (lon, lat)``. When *candidate_nodes* is
    supplied, only those graph nodes participate in the nearest-node lookup.
    """
    nodes = graph.nodes
    node_ids = np.fromiter(
        (
            node_id
            for node_id in nodes
            if candidate_nodes is None or node_id in candidate_nodes
        ),
        dtype=np.int64,
    )
    if node_ids.size == 0:
        raise ValueError("The routing graph has no candidate nodes to snap to")
    coords = np.array([nodes[nid] for nid in node_ids])  # (N, 2): lon, lat

    lon1 = np.radians(lon)
    lat1 = np.radians(lat)
    lat2r = np.radians(coords[:, 1])
    lon2r = np.radians(coords[:, 0])

    dlat = lat2r - lat1
    dlon = lon2r - lon1
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2r) * np.sin(dlon / 2) ** 2
    dists = 2 * 6_371_000.0 * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))

    idx = int(np.argmin(dists))
    return int(node_ids[idx]), float(dists[idx])


def _snap_coordinate(
    lat: float, lon: float, label: str, graph,
    fallback_radius: float | None = None,
):
    """Snap to the nearest node in the routable largest SCC.

    An isolated or disconnected graph node must not shadow a nearby connected
    node that is still inside the endpoint's existing snap limit. Destination
    fallback remains capped at its configured radius; origin snaps use
    SNAP_RADIUS_M. Returns (node_id, distance_m, snapped_lat, snapped_lon,
    used_fallback).
    """
    node_id, dist_m = _find_nearest_node(
        lat, lon, graph, candidate_nodes=graph.scc_nodes
    )
    node_lon, node_lat = graph.nodes[node_id]
    snap_limit_m = max(
        SNAP_RADIUS_M,
        fallback_radius if fallback_radius is not None else SNAP_RADIUS_M,
    )
    used_fallback = dist_m > SNAP_RADIUS_M

    if dist_m > snap_limit_m:
        nearest_node_id, nearest_node_distance_m = _find_nearest_node(lat, lon, graph)
        disconnected_detail = ""
        if nearest_node_id not in graph.scc_nodes:
            disconnected_detail = (
                f" The overall nearest graph node {nearest_node_id} is in a "
                f"disconnected section ({nearest_node_distance_m:.0f} m away); "
                f"the nearest connected node is outside the permitted snap limit."
            )
        raise HTTPException(
            status_code=400,
            detail=(
                f"{label}: selected coordinate (lat={lat:.6f}, lon={lon:.6f}) "
                f"is {dist_m:.0f} m away from nearest graph node in the largest "
                f"strongly connected component {node_id} "
                f"(lat={node_lat:.6f}, lon={node_lon:.6f}); this exceeds "
                f"the {snap_limit_m:.0f} m snap radius. "
                f"This location may be outside the supported routing coverage "
                f"or the road network may be too sparse nearby. "
                f"Try a point closer to a connected mapped road."
                f"{disconnected_detail}"
            ),
        )

    if node_id not in graph.scc_nodes:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{label}: nearest reachable road node is in a disconnected "
                f"section of the road network (outside the largest strongly "
                f"connected component). The road graph cannot route through "
                f"this area."
            ),
        )

    return node_id, dist_m, node_lat, node_lon, used_fallback


# ── Mode auto-resolution ────────────────────────────────────────
def _resolve_mode(departure_datetime: str, mode: str | None) -> str:
    """Resolve mode from date when user omits it; validate when provided."""
    import pandas as pd
    from backend.predict_snapshot import FORECAST_START, REPLAY_END, REPLAY_START

    try:
        dstr = pd.Timestamp(departure_datetime).strftime("%Y-%m-%d")
    except Exception:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid departure datetime: '{departure_datetime}'",
        )

    if mode is not None:
        if mode not in ("replay", "forecast"):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid mode '{mode}'; must be 'replay' or 'forecast'",
            )
        # Validate mode against date window
        if mode == "replay" and dstr > REPLAY_END:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"mode='replay' is only valid for {REPLAY_START}..{REPLAY_END}, "
                    f"got {dstr}"
                ),
            )
        if mode == "forecast" and dstr < FORECAST_START:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"mode='forecast' is only valid from {FORECAST_START}, got {dstr}"
                ),
            )
        return mode

    # Auto-resolve from date
    if dstr < REPLAY_START:
        raise HTTPException(
            status_code=422,
            detail=f"Date {dstr} precedes first observed date {REPLAY_START}",
        )
    if dstr <= REPLAY_END:
        return "replay"
    return "forecast"


# ── Route option serialization ───────────────────────────────────
def _serialize_route_option(
    option,
    vehicle: Opt[Vehicle] = None,
    traffic_coverage: dict[str, Any] | None = None,
    energy_estimates: dict[str, dict[str, dict]] | None = None,
    selected_profile: tuple[str, str] | None = None,
) -> dict:
    """Flatten one RouteResult into the public route_options contract."""
    base = {
        "id": option.option_id,
        "label": option.label,
        "objective": option.objective,
        # Legacy distance remains graph-routed-only for compatibility.
        "distance_km": option.total_distance_km,
        "distance_km_basis": "graph_routed_edges_only",
        "graph_routed_distance_m": option.total_distance_m,
        "graph_routed_distance_km": option.total_distance_km,
        "origin_connector_distance_m": option.origin_connector_distance_m,
        "destination_connector_distance_m": option.destination_connector_distance_m,
        "total_displayed_distance_m": option.total_displayed_distance_m,
        "total_displayed_distance_km": option.total_displayed_distance_km,
        "total_displayed_distance_basis": (
            "graph_edge_distance_plus_straight_line_endpoint_connectors"
        ),
        "geometry_connectors": option.geometry_connectors,
        "eta_minutes": option.reported_eta_minutes,
        "graph_travel_time_estimate_seconds": option.predicted_travel_time_seconds,
        "connector_travel_time_estimate_seconds": None,
        "eta_includes_connectors": False,
        "search_time_seconds": option.search_time_seconds,
        "predicted_travel_time_seconds": option.predicted_travel_time_seconds,
        "mean_ratio": option.weighted_mean_ratio,
        "max_ratio": option.max_ratio,
        "edge_count": option.edge_count,
        "synthetic_reverse_edges": option.synthetic_reverse_edge_count,
        "optimization_cost": option.optimization_cost,
        "optimization_cost_unit": option.optimization_cost_unit,
        "warnings": option.warnings,
        "route": option.path,
        "route_coordinates": option.route_coordinates,
    }

    if traffic_coverage is not None:
        base.update(traffic_coverage)

    from backend.energy import energy_estimates_for_distance

    if energy_estimates is None:
        energy_estimates = energy_estimates_for_distance(option.total_distance_km)
    base["energy_estimates"] = energy_estimates

    selected_estimate = None
    if selected_profile is not None:
        category, energy_type = selected_profile
        selected_estimate = energy_estimates.get(category, {}).get(energy_type)

    if vehicle is not None:
        from backend.energy import calculate_energy

        selected_estimate = calculate_energy(
            energy_type=vehicle.energy_type,
            efficiency=vehicle.efficiency,
            energy_price=vehicle.energy_price,
            battery_capacity_kwh=vehicle.battery_capacity_kwh,
            distance_km=option.total_distance_km,
        )
        selected_estimate.update({
            "vehicle_category": vehicle.category,
            "energy_type": vehicle.energy_type,
            "energy_price_unit": {
                "petrol": "INR/L",
                "diesel": "INR/L",
                "cng": "INR/kg",
                "electric": "INR/kWh",
            }[vehicle.energy_type],
            "currency": "INR",
            "reference_location": None,
            "estimate_basis": "User-provided values from a legacy API client.",
            "price_is_live": False,
            "is_approximate": False,
        })

    if selected_estimate is not None:
        base.update(selected_estimate)

    base["optimization_cost_includes_connectors"] = False
    return base


def _route_traffic_coverage(
    option, live_override_segment_ids: set[int]
) -> dict[str, Any]:
    """Summarize live coverage for the edges in one returned route.

    Synthetic reverse edges inherit their traffic ratio from their parent
    segment, matching ``join_snapshot_and_weight``. No covered edges means
    ``historical_fallback``; partial coverage is ``mixed``; full coverage is
    ``tomtom_live``.
    """
    segment_ids: list[int | None] = []
    for edge in option.path:
        segment_field = (
            "parent_segment_id"
            if edge.get("edge_type") == "synthetic_reverse"
            else "segmentId"
        )
        try:
            segment_ids.append(int(edge[segment_field]))
        except (KeyError, TypeError, ValueError, OverflowError):
            segment_ids.append(None)

    total = len(segment_ids)
    live_count = sum(
        segment_id is not None and segment_id in live_override_segment_ids
        for segment_id in segment_ids
    )
    coverage_percent = (100.0 * live_count / total) if total else 0.0

    if live_count == 0:
        status = "none"
        source = "historical_fallback"
    elif live_count == total:
        status = "full"
        source = "tomtom_live"
    else:
        status = "partial"
        source = "mixed"

    return {
        "traffic_source": source,
        "traffic_coverage_status": status,
        "traffic_segments_total": total,
        "traffic_segments_with_live_overrides": live_count,
        "traffic_coverage_percent": round(coverage_percent, 2),
        "historical_prediction_fallback_used": live_count < total and total > 0,
    }


# ── POST /route ──────────────────────────────────────────────────
@app.post("/route", response_class=TimedRouteJSONResponse)
def post_route(req: RouteRequest):
    t_start = time.perf_counter()

    graph = _get_graph()
    stack = _get_stack()
    tomtom = _tomtom_client

    # ── Snap coordinates to graph nodes ──
    t_snap = time.perf_counter()
    t_origin_snap = time.perf_counter()
    origin_id, origin_snap_m, origin_lat, origin_lon, origin_used_fallback = _snap_coordinate(
        req.origin_lat, req.origin_lon, "Origin", graph,
    )
    origin_snap_seconds = time.perf_counter() - t_origin_snap
    t_destination_snap = time.perf_counter()
    dest_id, dest_snap_m, dest_lat, dest_lon, dest_used_fallback = _snap_coordinate(
        req.dest_lat, req.dest_lon, "Destination", graph,
        fallback_radius=DEST_FALLBACK_RADIUS_M,
    )
    destination_snap_seconds = time.perf_counter() - t_destination_snap
    # Preserve user's actual destination for UI marker
    dest_actual_lat = req.dest_lat
    dest_actual_lon = req.dest_lon
    t_snap_done = time.perf_counter()

    # ── Resolve mode ──
    mode = _resolve_mode(req.departure_datetime, req.mode)

    # ── Prediction snapshot (CatBoost) ──
    t_pred = time.perf_counter()
    try:
        from backend.predict_snapshot import SnapshotError, predict_snapshot

        snapshot, snap_info = predict_snapshot(req.departure_datetime, mode, stack=stack)
    except SnapshotError as e:
        raise HTTPException(status_code=422, detail=f"Prediction error: {e}")
    t_pred_done = time.perf_counter()

    # ── TomTom live traffic (hybrid override) ──
    traffic_info = {
        "source": "historical_fallback",
        "data_available": False,
        "incident_count": 0,
        "tomtom_segments_queried": 0,
        "tomtom_segments_matched": 0,
        "query_status": "not_configured",
        "query_complete": None,
        "query_timed_out": False,
        "query_failed_segments": 0,
        "query_timed_out_segments": 0,
        "query_not_started_segments": 0,
        "query_cancelled_segments": 0,
        "query_requested_segments": 0,
        "query_succeeded_segments": 0,
        "query_sampled": False,
    }
    live_override_segment_ids: set[int] = set()
    snapshot_segment_ids = _snapshot_segment_ids(snapshot)
    candidate_route_seconds = 0.0
    candidate_join_seconds = 0.0
    candidate_adjacency_seconds = 0.0
    candidate_search_seconds = 0.0
    candidate_segment_ids: list[int] = []
    tomtom_query_limit = 0

    if tomtom is not None and tomtom.available:
        try:
            import pandas as pd
            from backend.tomtom import R_MAX, R_MIN

            from backend.route import (
                build_weighted_adjacency,
                generate_route_options,
                join_snapshot_and_weight,
            )

            # Route once on the unchanged CatBoost snapshot to identify the
            # road segments that can affect these three alternatives.
            t_candidate = time.perf_counter()
            candidate_diagnostics: dict[str, float] = {}
            t_candidate_join = time.perf_counter()
            candidate_edges = join_snapshot_and_weight(graph, snapshot)
            candidate_join_seconds = time.perf_counter() - t_candidate_join
            t_candidate_adjacency = time.perf_counter()
            candidate_adjacency = build_weighted_adjacency(candidate_edges)
            candidate_adjacency_seconds = time.perf_counter() - t_candidate_adjacency
            candidate_options = generate_route_options(
                origin_id,
                dest_id,
                graph,
                candidate_adjacency,
                req.departure_datetime,
                mode,
                geometry_store=None,
                diagnostics=candidate_diagnostics,
            )
            candidate_search_seconds = candidate_diagnostics.get("search_seconds", 0.0)
            candidate_route_seconds = time.perf_counter() - t_candidate
            candidate_segment_ids = _route_candidate_segment_ids(
                candidate_options,
                snapshot_segment_ids,
            )
            tomtom_query_limit = _tomtom_route_query_limit(tomtom)

            # Evenly sample route-relevant segments within a four-second rate
            # budget; the client's limiter still enforces its configured quota.
            t_tomtom = time.perf_counter()
            tomtom_results = tomtom.get_flow_for_segments_concurrent(
                candidate_segment_ids,
                _segment_midpoints,
                max_queries=tomtom_query_limit,
            )
            tomtom_time = time.perf_counter() - t_tomtom

            # A partial batch remains usable for route weighting, but is never
            # represented as a complete TomTom snapshot.
            traffic_info["query_status"] = getattr(
                tomtom_results, "status", "unknown"
            )
            traffic_info["query_complete"] = getattr(
                tomtom_results, "complete", None
            )
            traffic_info["query_timed_out"] = bool(
                getattr(tomtom_results, "timed_out", False)
            )
            traffic_info["query_failed_segments"] = int(
                getattr(tomtom_results, "failed_count", 0)
            )
            traffic_info["query_timed_out_segments"] = int(
                getattr(tomtom_results, "timed_out_count", 0)
            )
            traffic_info["query_not_started_segments"] = int(
                getattr(tomtom_results, "not_started_count", 0)
            )
            traffic_info["query_cancelled_segments"] = int(
                getattr(tomtom_results, "cancelled_count", 0)
            )
            traffic_info["query_requested_segments"] = int(
                getattr(tomtom_results, "requested_count", 0)
            )
            traffic_info["query_succeeded_segments"] = int(
                getattr(tomtom_results, "succeeded_count", len(tomtom_results))
            )
            traffic_info["query_sampled"] = bool(
                getattr(tomtom_results, "sampled", False)
            )
            traffic_info["tomtom_segments_queried"] = int(
                getattr(
                    tomtom_results,
                    "requested_count",
                    min(len(candidate_segment_ids), tomtom_query_limit),
                )
            )
            traffic_info["tomtom_query_seconds"] = round(tomtom_time, 3)
            traffic_info["tomtom_segments_with_midpoint"] = sum(
                1
                for segment_id in candidate_segment_ids[:tomtom_query_limit]
                if segment_id in _segment_midpoints
            )
            batch_metrics = getattr(tomtom_results, "metrics", {})
            traffic_info["tomtom_cache_hits"] = int(batch_metrics.get("cache_hits", 0))
            traffic_info["tomtom_http_requests"] = int(batch_metrics.get("http_requests", 0))
            traffic_info["tomtom_retries"] = int(batch_metrics.get("retry_count", 0))
            traffic_info["tomtom_rate_wait_seconds"] = float(
                batch_metrics.get("rate_wait_seconds", 0.0)
            )
            traffic_info["tomtom_http_seconds"] = float(
                batch_metrics.get("http_seconds", 0.0)
            )

            valid_results = {}
            overrides: dict[int, float] = {}
            for raw_segment_id, flow in tomtom_results.items():
                if isinstance(raw_segment_id, (bool, np.bool_)) or not isinstance(
                    raw_segment_id, (int, np.integer)
                ):
                    continue
                segment_id = int(raw_segment_id)
                if segment_id not in snapshot_segment_ids:
                    continue

                raw_ratio = getattr(flow, "ratio", None)
                if isinstance(raw_ratio, (bool, np.bool_)) or not isinstance(
                    raw_ratio, (int, float, np.number)
                ):
                    continue
                try:
                    ratio = float(raw_ratio)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(ratio) or not R_MIN <= ratio <= R_MAX:
                    continue

                overrides[segment_id] = ratio
                valid_results[segment_id] = flow

            if overrides:
                # Only valid, snapshot-matching ratios are applied. Keep their
                # segment IDs to measure coverage on each final route below.
                override_series = snapshot["segmentId"].map(overrides)
                mask = override_series.notna()
                snapshot.loc[mask, "clipped_ratio"] = override_series[mask].values
                live_override_segment_ids = set(overrides)

                traffic_info["source"] = "tomtom_live"
                traffic_info["data_available"] = True
                traffic_info["incident_count"] = sum(
                    1
                    for flow in valid_results.values()
                    if getattr(flow, "road_closure", False)
                )

            traffic_info["tomtom_segments_matched"] = len(overrides)

        except Exception as e:
            # TomTom failure — fall back to historical
            traffic_info["source"] = "historical_fallback"
            traffic_info["data_available"] = False
            traffic_info["tomtom_segments_matched"] = 0
            traffic_info["query_status"] = "error"
            traffic_info["query_complete"] = False
            live_override_segment_ids.clear()
            traffic_info["error"] = type(e).__name__

    # ── Edge weighting ──
    t_weight = time.perf_counter()
    try:
        from backend.route import (
            GraphLoadError,
            build_weighted_adjacency,
            join_snapshot_and_weight,
        )

        weighted_edges = join_snapshot_and_weight(graph, snapshot)
        t_join_done = time.perf_counter()
        weighted_adj = build_weighted_adjacency(weighted_edges)
    except GraphLoadError as e:
        raise HTTPException(status_code=500, detail=f"Graph weighting error: {e}")
    t_weight_done = time.perf_counter()

    # ── Multi-objective routing on the same graph + traffic snapshot ──
    t_dijk = time.perf_counter()
    route_generation_timings: dict[str, float] = {}
    try:
        from backend.road_geometry import RoadGeometryError
        from backend.route import attach_endpoint_connectors, generate_route_options

        route_options = generate_route_options(
            origin_id,
            dest_id,
            graph,
            weighted_adj,
            req.departure_datetime,
            mode,
            geometry_store=_road_geometry_store,
            diagnostics=route_generation_timings,
        )
    except RoadGeometryError as e:
        raise HTTPException(status_code=500, detail=f"Route geometry error: {e}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Routing error: {e}")
    t_dijk_done = time.perf_counter()

    if not route_options:
        raise HTTPException(status_code=400, detail="Routing error: NO_ROUTE_OPTIONS")

    # Add straight-line endpoint connectors to the returned geometry while
    # keeping graph-route metrics, ETA, and objective costs unchanged.
    attach_endpoint_connectors(
        route_options,
        origin_actual=(req.origin_lat, req.origin_lon),
        origin_snapped=(origin_lat, origin_lon),
        origin_distance_m=origin_snap_m,
        destination_actual=(dest_actual_lat, dest_actual_lon),
        destination_snapped=(dest_lat, dest_lon),
        destination_distance_m=dest_snap_m,
    )
    primary = route_options[0]
    route_traffic = [
        _route_traffic_coverage(option, live_override_segment_ids)
        for option in route_options
    ]
    primary_traffic = route_traffic[0]

    # Warnings describe only live overrides on the specific returned route.
    for option, coverage in zip(route_options, route_traffic):
        total = coverage["traffic_segments_total"]
        live = coverage["traffic_segments_with_live_overrides"]
        if coverage["traffic_coverage_status"] == "full":
            option.warnings.append(
                f"Live TomTom traffic covers all {total} route segments"
            )
        elif coverage["traffic_coverage_status"] == "partial":
            option.warnings.append(
                f"Partial TomTom traffic: {live}/{total} route segments overridden; "
                "historical prediction used for the remaining segments"
            )

    # ── Backend-configured energy estimates for every alternative ──
    # The profile service uses each option's graph-routed distance only; endpoint
    # connector distances remain excluded from energy consumption and cost.
    from backend.energy import (
        TRAVEL_MODE_VEHICLE_CATEGORIES,
        calculate_energy,
        energy_estimates_for_distance,
    )

    energy_estimates_by_route = [
        energy_estimates_for_distance(option.total_distance_km)
        for option in route_options
    ]
    if req.vehicle is not None:
        selected_profile = (req.vehicle.category, req.vehicle.energy_type)
        primary_energy = calculate_energy(
            energy_type=req.vehicle.energy_type,
            efficiency=req.vehicle.efficiency,
            energy_price=req.vehicle.energy_price,
            battery_capacity_kwh=req.vehicle.battery_capacity_kwh,
            distance_km=primary.total_distance_km,
        )
        primary_energy.update({
            "vehicle_category": req.vehicle.category,
            "energy_type": req.vehicle.energy_type,
            "energy_price_unit": {
                "petrol": "INR/L",
                "diesel": "INR/L",
                "cng": "INR/kg",
                "electric": "INR/kWh",
            }[req.vehicle.energy_type],
            "currency": "INR",
            "reference_location": None,
            "estimate_basis": "User-provided values from a legacy API client.",
            "price_is_live": False,
            "is_approximate": False,
        })
    else:
        selected_category = TRAVEL_MODE_VEHICLE_CATEGORIES.get(req.travel_mode)
        selected_profile = (
            (selected_category, req.energy_type)
            if selected_category is not None
            else None
        )
        primary_energy = (
            energy_estimates_by_route[0].get(selected_category, {}).get(req.energy_type)
            if selected_category is not None
            else None
        )

    serialized_route_options = [
        _serialize_route_option(
            option,
            req.vehicle,
            coverage,
            option_energy_estimates,
            selected_profile,
        )
        for option, coverage, option_energy_estimates in zip(
            route_options, route_traffic, energy_estimates_by_route
        )
    ]
    active_category = (
        req.vehicle.category
        if req.vehicle is not None
        else TRAVEL_MODE_VEHICLE_CATEGORIES.get(req.travel_mode)
    )
    active_energy_type = (
        req.vehicle.energy_type if req.vehicle is not None else req.energy_type
    )
    energy_profile_metadata = {
        "travel_mode": req.travel_mode,
        "vehicle_category": active_category,
        "energy_type": active_energy_type,
        "estimate_available": primary_energy is not None,
        "assumptions": primary_energy,
        "unavailable_reason": (
            None
            if primary_energy is not None
            else "unsupported_travel_mode"
            if active_category is None
            else "backend_default_unavailable"
        ),
    }

    route_path = primary.path
    route_coords = primary.route_coordinates

    response = {
        "status": "success",
        "origin": {
            "latitude": origin_lat,
            "longitude": origin_lon,
            "actual_latitude": req.origin_lat,
            "actual_longitude": req.origin_lon,
            "node_id": origin_id,
        },
        "destination": {
            "latitude": dest_lat,
            "longitude": dest_lon,
            "node_id": dest_id,
            "actual_latitude": dest_actual_lat,
            "actual_longitude": dest_actual_lon,
        },
        # ── Legacy primary (Fastest) fields ──
        # Legacy distance remains graph-routed-only; total_displayed_distance
        # additionally includes explicitly identified straight-line connectors.
        "distance_km": primary.total_distance_km,
        "distance_km_basis": "graph_routed_edges_only",
        "graph_routed_distance_m": primary.total_distance_m,
        "graph_routed_distance_km": primary.total_distance_km,
        "origin_connector_distance_m": primary.origin_connector_distance_m,
        "destination_connector_distance_m": primary.destination_connector_distance_m,
        "total_displayed_distance_m": primary.total_displayed_distance_m,
        "total_displayed_distance_km": primary.total_displayed_distance_km,
        "total_displayed_distance_basis": (
            "graph_edge_distance_plus_straight_line_endpoint_connectors"
        ),
        "geometry_connectors": primary.geometry_connectors,
        "eta_minutes": primary.reported_eta_minutes,
        "search_time_seconds": primary.search_time_seconds,
        "predicted_travel_time_seconds": primary.predicted_travel_time_seconds,
        "graph_travel_time_estimate_seconds": primary.predicted_travel_time_seconds,
        "connector_travel_time_estimate_seconds": None,
        "eta_includes_connectors": False,
        "mean_ratio": primary.weighted_mean_ratio,
        "max_ratio": primary.max_ratio,
        "synthetic_reverse_edges": primary.synthetic_reverse_edge_count,
        "origin_snap_distance_m": origin_snap_m,
        "originSnapFallback": origin_used_fallback,
        "destination_snap_distance_m": dest_snap_m,
        "destinationSnapFallback": dest_used_fallback,
        "warnings": primary.warnings,
        "route": route_path,
        "route_coordinates": route_coords,
        # ── Multiple route comparison ──
        "route_options": serialized_route_options,
        "energy_profile": energy_profile_metadata,
        "request_time_seconds": 0.0,
        # ── Timing breakdown ──
        "timing_snap_seconds": round(t_snap_done - t_snap, 3),
        "timing_prediction_seconds": round(t_pred_done - t_pred, 3),
        "timing_tomtom_seconds": traffic_info.get("tomtom_query_seconds", 0),
        "timing_weight_seconds": round(t_weight_done - t_weight, 3),
        "timing_dijkstra_seconds": round(t_dijk_done - t_dijk, 3),
        "timing_route_options_seconds": round(t_dijk_done - t_dijk, 3),
        # timing_dijkstra_seconds and timing_route_options_seconds are LEGACY
        # aliases of this same measurement. All three time the full
        # multi-objective generation: up to 3 Dijkstra runs (fastest, shortest,
        # least_congested) + dedupe + metrics + coordinate building.
        # None of them measures a single Dijkstra execution.
        "timing_route_generation_seconds": round(t_dijk_done - t_dijk, 3),
        # Primary-route traffic classification. Batch query counts below remain
        # aggregate across the prediction snapshot, not route coverage counts.
        "trafficSource": primary_traffic["traffic_source"],
        "trafficDataAvailable": (
            primary_traffic["traffic_segments_with_live_overrides"] > 0
        ),
        "trafficCoverageStatus": primary_traffic["traffic_coverage_status"],
        "trafficRouteSegmentsTotal": primary_traffic["traffic_segments_total"],
        "trafficRouteSegmentsWithLiveOverrides": (
            primary_traffic["traffic_segments_with_live_overrides"]
        ),
        "trafficCoveragePercent": primary_traffic["traffic_coverage_percent"],
        "historicalPredictionFallbackUsed": (
            primary_traffic["historical_prediction_fallback_used"]
        ),
        "trafficIncidentCount": traffic_info["incident_count"],
        "trafficSegmentsQueried": traffic_info["tomtom_segments_queried"],
        "trafficSegmentsMatched": traffic_info["tomtom_segments_matched"],
        "trafficQueryStatus": traffic_info["query_status"],
        "trafficQueryComplete": traffic_info["query_complete"],
        "trafficQueryTimedOut": traffic_info["query_timed_out"],
        "trafficQueryFailedSegments": traffic_info["query_failed_segments"],
        "trafficQueryTimedOutSegments": traffic_info["query_timed_out_segments"],
        "trafficQueryNotStartedSegments": traffic_info["query_not_started_segments"],
        "trafficQueryCancelledSegments": traffic_info["query_cancelled_segments"],
        "trafficQueryRequestedSegments": traffic_info["query_requested_segments"],
        "trafficQuerySucceededSegments": traffic_info["query_succeeded_segments"],
        "trafficQuerySampled": traffic_info["query_sampled"],
    }

    # ── Top-level energy fields mirror the selected primary estimate ──
    if primary_energy is not None:
        for key, value in primary_energy.items():
            response[key] = value
        response["energy_distance_basis"] = "graph_routed_distance_km"

    # Include route-option serialization into the response dictionary, but not
    # the ASGI JSON encoding or network transfer measured by the frontend.
    elapsed = time.perf_counter() - t_start
    response["request_time_seconds"] = round(elapsed, 3)
    prediction_timing = snap_info.get("timing", {})
    _logger.info(
        "[/route] endpoint_total=%.3fs origin_snap=%.3fs destination_snap=%.3fs "
        "snap_total=%.3fs prediction=%.3fs (assembly=%.3fs catboost=%.3fs mapping=%.3fs) "
        "tomtom=%.3fs status=%s candidates=%d query_limit=%d requested=%d matched=%d "
        "cache_hits=%d http_requests=%d retries=%d rate_wait=%.3fs http=%.3fs "
        "candidate_routes=%.3fs (join=%.3fs adjacency=%.3fs search=%.3fs) "
        "final_weight=%.3fs (join=%.3fs adjacency=%.3fs) "
        "route_generation=%.3fs (search=%.3fs metrics=%.3fs geometry=%.3fs) "
        "alternatives=%d",
        elapsed,
        origin_snap_seconds,
        destination_snap_seconds,
        t_snap_done - t_snap,
        t_pred_done - t_pred,
        prediction_timing.get("assembly_s", 0.0),
        prediction_timing.get("predict_s", 0.0),
        prediction_timing.get("mapping_s", 0.0),
        traffic_info.get("tomtom_query_seconds", 0.0),
        traffic_info.get("query_status", "not_configured"),
        len(candidate_segment_ids),
        tomtom_query_limit,
        traffic_info.get("tomtom_segments_queried", 0),
        traffic_info.get("tomtom_segments_matched", 0),
        traffic_info.get("tomtom_cache_hits", 0),
        traffic_info.get("tomtom_http_requests", 0),
        traffic_info.get("tomtom_retries", 0),
        traffic_info.get("tomtom_rate_wait_seconds", 0.0),
        traffic_info.get("tomtom_http_seconds", 0.0),
        candidate_route_seconds,
        candidate_join_seconds,
        candidate_adjacency_seconds,
        candidate_search_seconds,
        t_weight_done - t_weight,
        t_join_done - t_weight,
        t_weight_done - t_join_done,
        t_dijk_done - t_dijk,
        route_generation_timings.get("search_seconds", 0.0),
        route_generation_timings.get("metrics_seconds", 0.0),
        route_generation_timings.get("geometry_seconds", 0.0),
        len(route_options),
    )

    return response


# ── Static file serving (frontend) ──────────────────────────────
from starlette.responses import FileResponse


@app.get("/", include_in_schema=False)
def serve_index():
    # The React build is published separately so the preserved legacy entry
    # point is not overwritten during integration or local builds.
    index = _FRONTEND_DIR / "react-index.html"
    if not index.exists():
        index = _FRONTEND_DIR / "index.html"
    if not index.exists():
        raise HTTPException(status_code=404, detail="Frontend not deployed")
    return FileResponse(str(index))


if _FRONTEND_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(_FRONTEND_DIR)), name="static")
