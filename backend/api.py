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

# ── Lazy-loaded singletons ───────────────────────────────────────
_graph = None
_stack = None
_tomtom_client = None
_segment_midpoints: dict[int, tuple[float, float]] = {}
_artifact_validation_reports: dict[Path, Any] = {}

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
    global _graph, _stack, _tomtom_client, _segment_midpoints
    from backend.artifact_paths import resolve_artifact_root
    from backend.artifact_validation import validate_artifacts
    from backend.route import load_graph
    from backend.predict_snapshot import ServingStack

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

    _graph = load_graph()
    _stack = ServingStack()
    _tomtom_client = _create_tomtom_client()

    # Precompute segment midpoints for TomTom queries
    _segment_midpoints = _build_segment_midpoints(_graph)

    if _tomtom_client.available:
        print("TomTom live traffic: ENABLED (API key configured)")
    else:
        print("TomTom live traffic: DISABLED (no API key — using historical fallback)")

    yield

    if _tomtom_client is not None:
        _tomtom_client.close()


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

app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# ── Place search provider (lazy singleton) ───────────────────────
from backend.places import PhotonProvider

_provider: PhotonProvider | None = None


def _get_provider() -> PhotonProvider:
    global _provider
    if _provider is None:
        _provider = PhotonProvider()
    return _provider


@app.on_event("shutdown")
def _shutdown_provider():
    global _provider
    if _provider is not None:
        _provider.close()
        _provider = None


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
    limit: int = Query(5, ge=1, le=10, description="Max results"),
):
    q = q.strip()
    if not q:
        raise HTTPException(status_code=422, detail="Query must not be empty or whitespace")

    provider = _get_provider()
    try:
        results = provider.search(q, lat=lat, lon=lon, limit=limit)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Provider error: {exc}")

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

    @field_validator(
        "efficiency", "energy_price", "battery_capacity_kwh", mode="before"
    )
    @classmethod
    def reject_boolean_numeric_inputs(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean values are not valid numeric inputs")
        return value

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str) -> str:
        if v not in ("car", "motorcycle", "scooter"):
            raise ValueError("category must be one of: car, motorcycle, scooter")
        return v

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
        """Require battery capacity only for electric vehicles."""
        if self.energy_type == "electric" and self.battery_capacity_kwh is None:
            raise ValueError("battery_capacity_kwh is required for electric vehicles")
        if self.battery_capacity_kwh is not None and self.energy_type != "electric":
            raise ValueError("battery_capacity_kwh can only be supplied for electric vehicles")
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
    vehicle: Opt[Vehicle] = Field(
        None,
        description="Optional vehicle profile for energy estimation. "
        "When omitted, no energy fields appear in the response.",
    )

    @field_validator(
        "origin_lat", "origin_lon", "dest_lat", "dest_lon", mode="before"
    )
    @classmethod
    def validate_coordinates_finite(cls, value: Any) -> Any:
        # Check values that can be represented as floats without replacing the
        # original input; Pydantic remains responsible for normal coercion and
        # type errors, followed by the geographic range constraints.
        if isinstance(value, bool):
            raise ValueError("Coordinates must be numeric, not booleans")
        try:
            numeric_value = float(value)
        except (TypeError, ValueError, OverflowError):
            return value
        if not math.isfinite(numeric_value):
            raise ValueError("Coordinates must be finite numbers")
        return value


# ── Coordinate snapping ─────────────────────────────────────────
def _find_nearest_node(lat: float, lon: float, graph) -> tuple[int, float]:
    """Vectorised haversine snap — returns (node_id, distance_m).

    The nodes dict stores ``node_id -> (lon, lat)``.
    """
    nodes = graph.nodes
    node_ids = np.array(list(nodes.keys()), dtype=np.int64)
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
    """Snap user coordinate to nearest graph node.

    Enforces SNAP_RADIUS_M radius and SCC membership.
    If *fallback_radius* is provided and the nearest node exceeds
    SNAP_RADIUS_M but is within *fallback_radius*, the snap is allowed
    (used for destination-only relaxed snapping).
    Returns (node_id, snap_distance_m, snapped_lat, snapped_lon, used_fallback).
    """
    node_id, dist_m = _find_nearest_node(lat, lon, graph)
    used_fallback = False

    if dist_m > SNAP_RADIUS_M:
        if fallback_radius is not None and dist_m <= fallback_radius:
            used_fallback = True
        else:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{label}: nearest graph node is {dist_m:.0f} m away, "
                    f"exceeds the {SNAP_RADIUS_M:.0f} m snap radius. "
                    f"This location may be outside the supported Delhi routing "
                    f"coverage, or the road network may be too sparse nearby. "
                    f"Try a point closer to a major road."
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

    node_lon, node_lat = graph.nodes[node_id]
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

    if vehicle is not None:
        from backend.energy import calculate_energy

        # Extract primitives from validated Vehicle model
        distance_km = option.total_distance_km
        energy = calculate_energy(
            energy_type=vehicle.energy_type,
            efficiency=vehicle.efficiency,
            energy_price=vehicle.energy_price,
            battery_capacity_kwh=vehicle.battery_capacity_kwh,
            distance_km=distance_km,
        )
        base.update(energy)
        base["energy_distance_basis"] = "graph_routed_distance_km"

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
@app.post("/route")
def post_route(req: RouteRequest):
    t_start = time.perf_counter()

    graph = _get_graph()
    stack = _get_stack()
    tomtom = _tomtom_client

    # ── Snap coordinates to graph nodes ──
    t_snap = time.perf_counter()
    origin_id, origin_snap_m, origin_lat, origin_lon, origin_used_fallback = _snap_coordinate(
        req.origin_lat, req.origin_lon, "Origin", graph,
    )
    dest_id, dest_snap_m, dest_lat, dest_lon, dest_used_fallback = _snap_coordinate(
        req.dest_lat, req.dest_lon, "Destination", graph,
        fallback_radius=DEST_FALLBACK_RADIUS_M,
    )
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

    if tomtom is not None and tomtom.available:
        try:
            import pandas as pd
            from backend.tomtom import R_MAX, R_MIN

            # Get unique segment IDs from snapshot
            all_seg_ids = snapshot["segmentId"].tolist()

            # Query TomTom for sampled segments (concurrent)
            t_tomtom = time.perf_counter()
            tomtom_results = tomtom.get_flow_for_segments_concurrent(
                all_seg_ids,
                _segment_midpoints,
                max_queries=80,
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
            traffic_info["tomtom_segments_queried"] = min(len(all_seg_ids), 80)
            traffic_info["tomtom_query_seconds"] = round(tomtom_time, 3)
            traffic_info["tomtom_segments_with_midpoint"] = sum(
                1 for seg_id in all_seg_ids[:80] if seg_id in _segment_midpoints
            )

            snapshot_segment_ids: set[int] = set()
            for raw_segment_id in all_seg_ids:
                try:
                    segment_id = int(raw_segment_id)
                except (TypeError, ValueError, OverflowError):
                    continue
                if segment_id == raw_segment_id:
                    snapshot_segment_ids.add(segment_id)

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
        weighted_adj = build_weighted_adjacency(weighted_edges)
    except GraphLoadError as e:
        raise HTTPException(status_code=500, detail=f"Graph weighting error: {e}")
    t_weight_done = time.perf_counter()

    # ── Multi-objective routing on the same graph + traffic snapshot ──
    t_dijk = time.perf_counter()
    try:
        from backend.route import attach_endpoint_connectors, generate_route_options

        route_options = generate_route_options(
            origin_id,
            dest_id,
            graph,
            weighted_adj,
            req.departure_datetime,
            mode,
        )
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

    # ── Energy estimation (if vehicle provided) ──
    # Compute after routing to keep energy.py independent of route.py
    if req.vehicle is not None:
        from backend.energy import calculate_energy
        v = req.vehicle
        primary_distance_km = primary.total_distance_km
        primary_energy = calculate_energy(
            energy_type=v.energy_type,
            efficiency=v.efficiency,
            energy_price=v.energy_price,
            battery_capacity_kwh=v.battery_capacity_kwh,
            distance_km=primary_distance_km,
        )

    route_path = primary.path
    route_coords = primary.route_coordinates
    elapsed = time.perf_counter() - t_start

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
        "route_options": [
            _serialize_route_option(option, req.vehicle, coverage)
            for option, coverage in zip(route_options, route_traffic)
        ],
        "request_time_seconds": round(elapsed, 3),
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

    # ── Top-level energy fields (mirror primary option) ──
    if req.vehicle is not None:
        for key, value in primary_energy.items():
            response[key] = value
        response["energy_distance_basis"] = "graph_routed_distance_km"

    return response


# ── Static file serving (frontend) ──────────────────────────────
from starlette.responses import FileResponse


@app.get("/", include_in_schema=False)
def serve_index():
    index = _FRONTEND_DIR / "index.html"
    if not index.exists():
        raise HTTPException(status_code=404, detail="Frontend not deployed")
    return FileResponse(str(index))


if _FRONTEND_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(_FRONTEND_DIR)), name="static")
