"""R4/R7 — ROUTING / GRAPH WEIGHTING MODULE.

Loads R1 graph artifacts + R3 prediction snapshot, builds weighted
adjacency, runs Dijkstra or A* shortest-path, reconstructs paths with
full edge-level metadata, and computes route metrics.

Weight formula:
    weight_seconds = (distance_m / 1000) / speedLimit_kmh * 3600 * clipped_ratio
                   = distance_m / (speedLimit_kmh / 3.6) * clipped_ratio

C0 = 1.60 applied ONLY to reported ETA, NOT to search weights.

R3 clipped_ratio is the sole source of congestion ratios.

R7: A* uses a query-specific minimum weighted-cost / geometric-distance
    ratio, with a zero-heuristic fallback when the bound is unavailable.
"""
from __future__ import annotations

import heapq
import itertools
import json
import math
import pickle
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, cast
import numpy as np
import pandas as pd

if __package__:
    from .artifact_paths import DEFAULT_ARTIFACT_ROOT, artifact_path
    from .road_geometry import (
        InvalidRoadGeometryError,
        MissingRoadGeometryError,
        RoadGeometryStore,
        coordinate_distance_m,
        orient_geometry_for_edge,
    )
else:  # Preserve evaluation scripts that import route from backend/ directly.
    from artifact_paths import DEFAULT_ARTIFACT_ROOT, artifact_path
    from road_geometry import (
        InvalidRoadGeometryError,
        MissingRoadGeometryError,
        RoadGeometryStore,
        coordinate_distance_m,
        orient_geometry_for_edge,
    )

# ── Project root (backend/ is one level below root) ──────────────
PROJECT_ROOT = DEFAULT_ARTIFACT_ROOT

# ── Locked constants ──────────────────────────────────────────────
R_MIN = 0.5
C0 = 1.60

WEIGHT_SNAPSHOT_WARNING = (
    "R4 v1: all edges use departure-hour predicted ratios "
    "(no hour-crossing update)"
)

GRAPH_DIR = str(artifact_path("cleaned/graph"))

EXPECTED_NODE_COUNT = 18916
EXPECTED_EDGE_COUNT = 42700
EXPECTED_SCC_COUNT = 18865


class _ImmutableNodeCoordinates(Mapping):
    """Private, copied coordinate map used with immutable graph snapshots."""

    __slots__ = ("_coordinates", "_cache_safe")

    def __init__(self, nodes: Mapping):
        copied = {}
        cache_safe = True
        for node, coordinate in nodes.items():
            if type(node) is not int:
                cache_safe = False
            if isinstance(coordinate, list):
                coordinate = tuple(coordinate)
            if not isinstance(coordinate, tuple):
                cache_safe = False
            elif any(
                not isinstance(part, (int, float, np.number, str, bytes, type(None)))
                for part in coordinate
            ):
                cache_safe = False
            copied[node] = coordinate
        object.__setattr__(self, "_coordinates", MappingProxyType(copied))
        object.__setattr__(self, "_cache_safe", cache_safe)

    def __getitem__(self, node):
        return self._coordinates[node]

    def __iter__(self):
        return iter(self._coordinates)

    def __len__(self):
        return len(self._coordinates)

    def __setattr__(self, name, value):
        raise AttributeError("coordinate snapshots are immutable")

    @property
    def cache_safe(self) -> bool:
        return self._cache_safe


class _CoordinateOverlay(Mapping[int, tuple[float, float] | None]):
    """Small per-query coordinate additions over an immutable cached map."""

    __slots__ = ("_overlay", "_base")
    _overlay: Mapping[int, tuple[float, float] | None]
    _base: Mapping[int, tuple[float, float] | None]

    def __init__(
        self,
        overlay: Mapping[int, tuple[float, float] | None],
        base: Mapping[int, tuple[float, float] | None],
    ):
        object.__setattr__(self, "_overlay", overlay)
        object.__setattr__(self, "_base", base)

    def __getitem__(self, node):
        if node in self._overlay:
            return self._overlay[node]
        return self._base[node]

    def __iter__(self):
        yield from self._overlay
        for node in self._base:
            if node not in self._overlay:
                yield node

    def __len__(self):
        return len(self._overlay) + len(self._base)


class _ImmutableSCC(set):
    """Set-compatible immutable SCC membership snapshot."""

    __slots__ = ("_cache_safe",)

    def __init__(self, nodes):
        set.__init__(self, nodes)
        object.__setattr__(self, "_cache_safe", all(type(node) is int for node in self))

    def __setattr__(self, name, value):
        raise AttributeError("SCC snapshots are immutable")

    @property
    def cache_safe(self) -> bool:
        return self._cache_safe

    @staticmethod
    def _reject_mutation(*args, **kwargs):
        raise TypeError("SCC snapshots are immutable")

    add = _reject_mutation
    clear = _reject_mutation
    difference_update = _reject_mutation
    discard = _reject_mutation
    intersection_update = _reject_mutation
    pop = _reject_mutation
    remove = _reject_mutation
    symmetric_difference_update = _reject_mutation
    update = _reject_mutation
    __iand__ = _reject_mutation
    __ior__ = _reject_mutation
    __isub__ = _reject_mutation
    __ixor__ = _reject_mutation


# ── R4.1  Load verified graph ─────────────────────────────────────
class GraphLoadError(RuntimeError):
    pass


@dataclass
class GraphArtifacts:
    nodes: Mapping          # node_id -> (lon, lat)
    edges_df: pd.DataFrame  # all 42,700 directed edges
    adjacency: dict         # node_id -> [(neighbor, edge_key), ...]
    scc_nodes: set          # largest SCC node set
    metadata: dict          # graph_metadata.json


def load_graph(graph_dir: str | Path | None = None) -> GraphArtifacts:
    """Load R1 artifacts and verify counts against metadata.

    By default, resolve graph files from the shared artifact root at call time.
    An explicit ``graph_dir`` retains the existing override behavior.
    """
    t0 = time.perf_counter()
    graph_dir = Path(graph_dir) if graph_dir is not None else artifact_path("cleaned/graph")

    with open(graph_dir / "nodes.pkl", "rb") as f:
        nodes = pickle.load(f)
    with open(graph_dir / "adjacency.pkl", "rb") as f:
        adjacency = pickle.load(f)
    with open(graph_dir / "largest_scc_nodes.pkl", "rb") as f:
        scc_list = pickle.load(f)
    with open(graph_dir / "graph_metadata.json") as f:
        metadata = json.load(f)

    edges_df = pd.read_csv(graph_dir / "edges.csv")

    scc_nodes = _ImmutableSCC(scc_list)
    nodes = _ImmutableNodeCoordinates(nodes)

    # ── Verification ──
    errs = []
    if len(nodes) != EXPECTED_NODE_COUNT:
        errs.append(f"node count {len(nodes)} != {EXPECTED_NODE_COUNT}")
    if len(edges_df) != EXPECTED_EDGE_COUNT:
        errs.append(f"edge count {len(edges_df)} != {EXPECTED_EDGE_COUNT}")
    if len(scc_nodes) != EXPECTED_SCC_COUNT:
        errs.append(f"SCC count {len(scc_nodes)} != {EXPECTED_SCC_COUNT}")
    if metadata["node_count"] != EXPECTED_NODE_COUNT:
        errs.append(f"metadata node_count {metadata['node_count']} != {EXPECTED_NODE_COUNT}")
    if metadata["total_directed_edges"] != EXPECTED_EDGE_COUNT:
        errs.append(f"metadata total_directed_edges != {EXPECTED_EDGE_COUNT}")
    if metadata["largest_scc_size"] != EXPECTED_SCC_COUNT:
        errs.append(f"metadata largest_scc_size != {EXPECTED_SCC_COUNT}")
    if len(adjacency) != EXPECTED_NODE_COUNT:
        errs.append(f"adjacency node count {len(adjacency)} != {EXPECTED_NODE_COUNT}")
    if errs:
        raise GraphLoadError("R4.1 graph load verification FAILED: " + "; ".join(errs))

    load_s = time.perf_counter() - t0
    print(f"R4.1 graph loaded: {len(nodes)} nodes, {len(edges_df)} edges, "
          f"{len(scc_nodes)} SCC nodes in {load_s:.2f}s")

    return GraphArtifacts(
        nodes=nodes,
        edges_df=edges_df,
        adjacency=adjacency,
        scc_nodes=scc_nodes,
        metadata=metadata,
    )


# ── R4.3–R4.5  Join snapshot + compute edge weights ──────────────
@dataclass
class WeightedEdge:
    """Single edge with full metadata + weight."""
    edge_key: str
    segment_id: int
    parent_segment_id: Any      # int for observed (self), int for synthetic (parent)
    from_node: int
    to_node: int
    distance_m: float
    speedLimit_kmh: float
    frc: int
    streetName: str
    edge_type: str              # "observed" | "synthetic_reverse"
    clipped_ratio: float
    weight_seconds: float


class _FrozenWeightedEdge(WeightedEdge):
    """Immutable edge copy held by a weighted-adjacency snapshot."""

    __slots__ = ("_sealed",)

    def __init__(self, **values):
        super().__init__(**values)
        object.__setattr__(self, "_sealed", True)

    def __setattr__(self, name, value):
        if getattr(self, "_sealed", False):
            raise AttributeError("weighted snapshot edges are immutable")
        object.__setattr__(self, name, value)


def _freeze_weighted_edge(edge):
    if isinstance(edge, _FrozenWeightedEdge):
        return edge
    if isinstance(edge, WeightedEdge):
        return _FrozenWeightedEdge(**vars(edge))
    return edge


_SNAPSHOT_TOKEN_COUNTER = itertools.count(1)
_SNAPSHOT_TOKEN_LOCK = threading.Lock()


def _next_snapshot_token() -> int:
    with _SNAPSHOT_TOKEN_LOCK:
        return next(_SNAPSHOT_TOKEN_COUNTER)


class WeightedAdjacencySnapshot(dict[int, tuple[WeightedEdge, ...]]):
    """Read-only weighted adjacency with a unique per-build identity."""

    __slots__ = ("_snapshot_token", "_cache_safe")

    def __init__(self, adjacency: Mapping[int, Any]):
        if hasattr(self, "_snapshot_token"):
            raise TypeError("weighted snapshots cannot be reinitialized")
        dict.__init__(self)
        cache_safe = True
        for source, outgoing in adjacency.items():
            frozen_outgoing = tuple(_freeze_weighted_edge(edge) for edge in outgoing)
            if type(source) is not int or any(
                not isinstance(edge, _FrozenWeightedEdge)
                or type(edge.from_node) is not int
                or type(edge.to_node) is not int
                or type(edge.weight_seconds) not in (int, float)
                for edge in frozen_outgoing
            ):
                cache_safe = False
            dict.__setitem__(self, source, frozen_outgoing)
        object.__setattr__(self, "_snapshot_token", _next_snapshot_token())
        object.__setattr__(self, "_cache_safe", cache_safe)

    @property
    def snapshot_token(self) -> int:
        return self._snapshot_token

    @property
    def cache_safe(self) -> bool:
        return self._cache_safe

    def __setattr__(self, name, value):
        raise AttributeError("weighted adjacency snapshots are immutable")

    @staticmethod
    def _reject_mutation(*args, **kwargs):
        raise TypeError("weighted adjacency snapshots are immutable")

    __setitem__ = _reject_mutation
    __delitem__ = _reject_mutation
    clear = _reject_mutation
    pop = _reject_mutation
    popitem = _reject_mutation
    setdefault = _reject_mutation
    update = _reject_mutation
    __ior__ = _reject_mutation


def join_snapshot_and_weight(
    graph: GraphArtifacts,
    snapshot: pd.DataFrame,
) -> pd.DataFrame:
    """Join R3 snapshot onto edges, compute weight_seconds.

    - Observed edges: use their own segment_id's clipped_ratio
    - Synthetic reverse edges: use their parent segment_id's clipped_ratio
    - Real reverse twins: each uses its own segment_id's ratio

    Returns the edges DataFrame with clipped_ratio and weight_seconds columns.
    """
    edges = graph.edges_df.copy()

    # Build a ratio lookup from snapshot
    ratio_lookup = dict(zip(snapshot["segment_id"] if "segment_id" in snapshot.columns
                           else snapshot["segmentId"],
                           snapshot["clipped_ratio"]))
    snap_seg_col = "segmentId" if "segmentId" in snapshot.columns else "segment_id"

    # For observed edges: lookup by own segment_id
    # For synthetic reverse edges: lookup by parent_segment_id (the original segment)
    observed_mask = edges["edge_type"] == "observed"
    synthetic_mask = edges["edge_type"] == "synthetic_reverse"

    # Observed edges use their own segment_id
    edges.loc[observed_mask, "clipped_ratio"] = (
        edges.loc[observed_mask, "segment_id"].map(ratio_lookup)
    )

    # Synthetic reverse edges use their parent_segment_id
    # parent_segment_id is the original segment's ID (float due to CSV round-trip)
    edges.loc[synthetic_mask, "clipped_ratio"] = (
        edges.loc[synthetic_mask, "parent_segment_id"].astype(np.int64).map(ratio_lookup)
    )

    # ── Validation: no missing ratios ──
    missing = edges["clipped_ratio"].isna().sum()
    if missing > 0:
        raise GraphLoadError(f"R4.3 join: {missing} edges have no matching ratio")

    # ── R4.4: weight formula ──
    # CSV columns: distance (meters), speedLimit (km/h)
    edges["clipped_ratio"] = edges["clipped_ratio"].astype(np.float64)
    edges["weight_seconds"] = (
        (edges["distance"] / 1000.0)
        / edges["speedLimit"]
        * 3600.0
        * edges["clipped_ratio"]
    )

    # ── R4.5: positive weight guarantee ──
    ws = edges["weight_seconds"]
    n_bad = int((ws <= 0).sum())
    n_nan = int(ws.isna().sum())
    n_inf = int(np.isinf(ws).sum())
    if n_bad > 0 or n_nan > 0 or n_inf > 0:
        raise GraphLoadError(
            f"R4.5 FAILED: {n_bad} <= 0, {n_nan} NaN, {n_inf} inf weights"
        )

    print(f"R4.3–R4.5 weights computed: min={ws.min():.4f}, max={ws.max():.4f}, "
          f"median={ws.median():.4f}, p95={ws.quantile(0.95):.4f}, "
          f"p99={ws.quantile(0.99):.4f}")
    print(f"  observed edges: {observed_mask.sum()}, synthetic: {synthetic_mask.sum()}")

    return edges


# ── R4.7  Build query-time weighted adjacency ─────────────────────
def build_weighted_adjacency(
    weighted_edges: pd.DataFrame,
) -> WeightedAdjacencySnapshot:
    """Build weighted adjacency from the full edge DataFrame.

    Preserves parallel edges. Each adjacency entry is a frozen WeightedEdge.
    The returned snapshot cannot be mutated and has a unique identity for
    snapshot-scoped A* heuristic caching.
    """
    # Pre-extract arrays for speed
    from_nodes = weighted_edges["from_node"].to_numpy()
    edge_keys = weighted_edges["edge_key"].to_numpy()
    seg_ids = weighted_edges["segment_id"].to_numpy()
    par_ids = weighted_edges["parent_segment_id"].to_numpy()
    to_nodes = weighted_edges["to_node"].to_numpy()
    distances = weighted_edges["distance"].to_numpy()
    speeds = weighted_edges["speedLimit"].to_numpy()
    frcs = weighted_edges["frc"].to_numpy()
    streets = weighted_edges["streetName"].to_numpy()
    edge_types = weighted_edges["edge_type"].to_numpy()
    ratios = weighted_edges["clipped_ratio"].to_numpy()
    weights = weighted_edges["weight_seconds"].to_numpy()

    adj: dict[int, list[WeightedEdge]] = {}
    for i in range(len(weighted_edges)):
        pid = int(par_ids[i]) if not np.isnan(par_ids[i]) else int(seg_ids[i])
        street = "" if pd.isna(streets[i]) else str(streets[i])
        we = _FrozenWeightedEdge(
            edge_key=str(edge_keys[i]),
            segment_id=int(seg_ids[i]),
            parent_segment_id=pid,
            from_node=int(from_nodes[i]),
            to_node=int(to_nodes[i]),
            distance_m=float(distances[i]),
            speedLimit_kmh=float(speeds[i]),
            frc=int(frcs[i]),
            streetName=street,
            edge_type=str(edge_types[i]),
            clipped_ratio=float(ratios[i]),
            weight_seconds=float(weights[i]),
        )
        fn = int(from_nodes[i])
        if fn in adj:
            adj[fn].append(we)
        else:
            adj[fn] = [we]
    return WeightedAdjacencySnapshot(adj)


# ── R4.8–R4.10  Dijkstra + path reconstruction ───────────────────
@dataclass
class RouteResult:
    success: bool
    reason: str = ""
    departure_datetime: str = ""
    mode: str = ""
    origin_node: int = 0
    destination_node: int = 0
    path: list[dict] = field(default_factory=list)
    total_distance_m: float = 0.0
    total_distance_km: float = 0.0
    search_time_seconds: float = 0.0
    # ETA basis before C0 calibration; equals sum(weight_seconds), same value
    # as search_time_seconds.
    predicted_travel_time_seconds: float = 0.0
    reported_eta_seconds: float = 0.0
    reported_eta_minutes: float = 0.0
    weighted_mean_ratio: float = 0.0
    max_ratio: float = 0.0
    edge_count: int = 0
    observed_edge_count: int = 0
    synthetic_reverse_edge_count: int = 0
    warnings: list[str] = field(default_factory=list)
    # Multi-route comparison metadata (defaults preserve the legacy contract)
    option_id: str = ""
    label: str = ""
    objective: str = ""
    optimization_cost: float = 0.0
    # "seconds" | "meters" | "excess_delay_seconds"
    optimization_cost_unit: str = ""
    route_coordinates: list[list[float]] = field(default_factory=list)
    origin_connector_distance_m: float = 0.0
    destination_connector_distance_m: float = 0.0
    total_displayed_distance_m: float = 0.0
    total_displayed_distance_km: float = 0.0
    geometry_connectors: list[dict[str, Any]] = field(default_factory=list)


def dijkstra(
    start_node: int,
    dest_node: int,
    weighted_adj: Mapping[int, Sequence[WeightedEdge]],
    scc_nodes: set[int],
    cost_fn: Callable[[WeightedEdge], float] | None = None,
) -> tuple[float, list[WeightedEdge]]:
    """Standard weighted Dijkstra with priority queue.

    Returns (total_objective_cost, path_edges) or raises if unreachable.
    SCC restriction enforced: both endpoints must be in scc_nodes.

    cost_fn optionally supplies a custom, strictly positive edge cost. When
    omitted, the existing traffic-weighted ``weight_seconds`` is used.

    Raises ValueError for invalid nodes, unreachable destinations, or
    non-positive / non-finite edge costs.
    """
    # R4.8 SCC restriction
    if start_node not in scc_nodes:
        raise ValueError("ORIGIN_OUTSIDE_SCC")
    if dest_node not in scc_nodes:
        raise ValueError("DESTINATION_OUTSIDE_SCC")

    if start_node == dest_node:
        return (0.0, [])

    # Dijkstra state
    dist: dict[int, float] = {start_node: 0.0}
    # predecessor: node -> (prev_node, WeightedEdge)
    pred: dict[int, tuple[int, WeightedEdge]] = {}
    visited: set[int] = set()
    heap: list[tuple[float, int]] = [(0.0, start_node)]

    while heap:
        d, u = heapq.heappop(heap)
        if u in visited:
            continue
        visited.add(u)

        if u == dest_node:
            break

        for we in weighted_adj.get(u, []):
            v = we.to_node
            # R4.8: all edges must have endpoints in SCC
            if v not in scc_nodes:
                continue
            edge_cost = we.weight_seconds if cost_fn is None else cost_fn(we)
            if not math.isfinite(edge_cost) or edge_cost <= 0:
                raise ValueError("INVALID_EDGE_COST")
            nd = d + edge_cost
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                pred[v] = (u, we)
                heapq.heappush(heap, (nd, v))

    if dest_node not in pred and dest_node != start_node:
        raise ValueError("UNREACHABLE")

    # Path reconstruction
    path_edges: list[WeightedEdge] = []
    cur = dest_node
    while cur != start_node:
        prev, we = pred[cur]
        path_edges.append(we)
        cur = prev
    path_edges.reverse()

    return (dist[dest_node], path_edges)


# ── R7.1–R7.5  A* with a graph-derived geometric lower bound ──────
# Earth radius for haversine (meters)
_EARTH_RADIUS_M = 6_371_000.0
_MAX_HAVERSINE_M = math.pi * _EARTH_RADIUS_M


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Haversine great-circle distance in meters."""
    rlat1, rlon1 = np.radians(lat1), np.radians(lon1)
    rlat2, rlon2 = np.radians(lat2), np.radians(lon2)
    dlat = rlat2 - rlat1
    dlon = rlon2 - rlon1
    a = np.sin(dlat / 2) ** 2 + np.cos(rlat1) * np.cos(rlat2) * np.sin(dlon / 2) ** 2
    a = float(np.clip(a, 0.0, 1.0))
    return float(2 * _EARTH_RADIUS_M * np.arcsin(np.sqrt(a)))


def _build_haversine_index(nodes: Mapping) -> dict[int, tuple[float, float]]:
    """Pre-compute lon/lat arrays for callers that still need the index."""
    return {nid: (lon, lat) for nid, (lon, lat) in nodes.items()}


def _compute_v_max(graph: GraphArtifacts) -> float:
    """Return the graph maximum speedLimit in meters per second."""
    v_max_kmh = float(graph.edges_df["speedLimit"].max())
    return v_max_kmh / 3.6  # convert km/h -> m/s


def _node_lon_lat(nodes: Mapping, node: int) -> tuple[float, float] | None:
    """Return valid (lon, lat), or None when a node has unusable coordinates."""
    try:
        value = nodes[node]
        if isinstance(value, (str, bytes)) or len(value) != 2:
            return None
        lon, lat = float(value[0]), float(value[1])
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        return None

    if (not math.isfinite(lon) or not math.isfinite(lat)
            or not -180.0 <= lon <= 180.0
            or not -90.0 <= lat <= 90.0):
        return None
    return lon, lat


@dataclass
class _AStarDiagnostics:
    """Per-query internal A* measurements; not part of the route response."""
    expanded_nodes: int = 0
    heap_pushes: int = 0
    stale_entries: int = 0
    reopened_nodes: int = 0
    alpha_seconds: float = 0.0
    alpha_cache_hits: int = 0
    heuristic_seconds: float = 0.0
    search_seconds: float = 0.0


@dataclass(frozen=True)
class _CachedAlpha:
    alpha: float
    coordinates: Mapping[int, tuple[float, float] | None]
    scc_nodes: _ImmutableSCC
    nodes: _ImmutableNodeCoordinates


_ASTAR_ALPHA_CACHE_CAPACITY = 32
_ASTAR_ALPHA_CACHE: OrderedDict[tuple[int, int, int], _CachedAlpha] = OrderedDict()
_ASTAR_ALPHA_CACHE_LOCK = threading.Lock()


def _clear_astar_alpha_cache() -> None:
    """Clear the bounded process-local alpha cache (primarily for tests)."""
    with _ASTAR_ALPHA_CACHE_LOCK:
        _ASTAR_ALPHA_CACHE.clear()


def _compute_astar_alpha(
    start_node: int,
    dest_node: int,
    weighted_adj: Mapping[int, Sequence[WeightedEdge]],
    scc_nodes: set[int],
    nodes: Mapping,
) -> tuple[float, dict[int, tuple[float, float] | None]]:
    coordinate_cache: dict[int, tuple[float, float] | None] = {}
    coordinate_valid = True
    geometric_edges: list[
        tuple[tuple[float, float], tuple[float, float], float]
    ] = []

    def coordinates_for(node: int) -> tuple[float, float] | None:
        nonlocal coordinate_valid
        if node not in coordinate_cache:
            coordinate_cache[node] = _node_lon_lat(nodes, node)
        coordinate = coordinate_cache[node]
        if coordinate is None:
            coordinate_valid = False
        return coordinate

    coordinates_for(start_node)
    coordinates_for(dest_node)

    if not isinstance(weighted_adj, dict):
        raise ValueError("INVALID_ADJACENCY")

    for source in scc_nodes:
        outgoing = weighted_adj.get(source, [])
        if not isinstance(outgoing, (list, tuple)):
            raise ValueError("INVALID_ADJACENCY")
        for edge in outgoing:
            if not isinstance(edge, WeightedEdge) or edge.from_node != source:
                raise ValueError("INVALID_ADJACENCY")
            try:
                in_scc = edge.to_node in scc_nodes
            except TypeError as exc:
                raise ValueError("INVALID_ADJACENCY") from exc

            try:
                edge_cost = float(edge.weight_seconds)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("INVALID_EDGE_COST") from exc
            if not math.isfinite(edge_cost) or edge_cost < 0.0:
                raise ValueError("INVALID_EDGE_COST")

            try:
                target_in_node_map = edge.to_node in nodes
            except TypeError as exc:
                raise ValueError("INVALID_ADJACENCY") from exc
            if not in_scc:
                if not target_in_node_map:
                    raise ValueError("INVALID_ADJACENCY")
                continue

            source_coordinate = coordinates_for(source)
            target_coordinate = coordinates_for(edge.to_node)
            if source_coordinate is None or target_coordinate is None:
                continue

            geometric_edges.append((source_coordinate, target_coordinate, edge_cost))

    ratios = np.empty(0, dtype=np.float64)
    if geometric_edges:
        source_lons = np.radians([item[0][0] for item in geometric_edges])
        source_lats = np.radians([item[0][1] for item in geometric_edges])
        target_lons = np.radians([item[1][0] for item in geometric_edges])
        target_lats = np.radians([item[1][1] for item in geometric_edges])
        dlat = target_lats - source_lats
        dlon = target_lons - source_lons
        haversine_a = (
            np.sin(dlat / 2.0) ** 2
            + np.cos(source_lats) * np.cos(target_lats)
            * np.sin(dlon / 2.0) ** 2
        )
        haversine_a = np.clip(haversine_a, 0.0, 1.0)
        displacements = 2.0 * _EARTH_RADIUS_M * np.arcsin(np.sqrt(haversine_a))
        costs = np.asarray([item[2] for item in geometric_edges], dtype=np.float64)
        if not np.isfinite(displacements).all() or np.any(displacements < 0.0):
            coordinate_valid = False
        else:
            positive_displacement = displacements > 0.0
            ratios = costs[positive_displacement] / displacements[positive_displacement]
            if not np.isfinite(ratios).all() or np.any(ratios < 0.0):
                coordinate_valid = False

    alpha = 0.0
    if coordinate_valid and ratios.size:
        minimum_ratio = float(np.min(ratios))
        if minimum_ratio > 0.0:
            alpha = math.nextafter(minimum_ratio, 0.0)
            if not math.isfinite(alpha * _MAX_HAVERSINE_M):
                alpha = 0.0
    return alpha, coordinate_cache


def _get_astar_alpha(
    start_node: int,
    dest_node: int,
    weighted_adj: Mapping[int, Sequence[WeightedEdge]],
    scc_nodes: set[int],
    nodes: Mapping,
) -> tuple[float, Mapping[int, tuple[float, float] | None], float, bool]:
    started = time.perf_counter()
    cacheable = (
        isinstance(weighted_adj, WeightedAdjacencySnapshot)
        and weighted_adj.cache_safe
        and isinstance(scc_nodes, _ImmutableSCC)
        and scc_nodes.cache_safe
        and isinstance(nodes, _ImmutableNodeCoordinates)
        and nodes.cache_safe
        and start_node in scc_nodes
        and dest_node in scc_nodes
    )
    cache_key = None
    if cacheable:
        snapshot = cast(WeightedAdjacencySnapshot, weighted_adj)
        cache_key = (snapshot.snapshot_token, id(scc_nodes), id(nodes))
        with _ASTAR_ALPHA_CACHE_LOCK:
            cached = _ASTAR_ALPHA_CACHE.get(cache_key)
            if (cached is not None and cached.scc_nodes is scc_nodes
                    and cached.nodes is nodes):
                _ASTAR_ALPHA_CACHE.move_to_end(cache_key)
                coordinates_for_query = {}
                query_alpha = cached.alpha
                missing = object()
                for node in (start_node, dest_node):
                    coordinate = cached.coordinates.get(node, missing)
                    if coordinate is missing:
                        coordinate = _node_lon_lat(nodes, node)
                        coordinates_for_query[node] = coordinate
                    if coordinate is None:
                        query_alpha = 0.0
                coordinate_map = (
                    _CoordinateOverlay(coordinates_for_query, cached.coordinates)
                    if coordinates_for_query else cached.coordinates
                )
                return (
                    query_alpha, coordinate_map,
                    time.perf_counter() - started, True,
                )

    alpha, coordinate_cache = _compute_astar_alpha(
        start_node, dest_node, weighted_adj, scc_nodes, nodes
    )
    if cacheable and cache_key is not None:
        cached_coordinates = MappingProxyType(coordinate_cache)
        candidate = _CachedAlpha(
            alpha=alpha,
            coordinates=cached_coordinates,
            scc_nodes=cast(_ImmutableSCC, scc_nodes),
            nodes=cast(_ImmutableNodeCoordinates, nodes),
        )
        with _ASTAR_ALPHA_CACHE_LOCK:
            cached = _ASTAR_ALPHA_CACHE.get(cache_key)
            if (cached is not None and cached.scc_nodes is scc_nodes
                    and cached.nodes is nodes):
                _ASTAR_ALPHA_CACHE.move_to_end(cache_key)
                alpha = cached.alpha
                coordinates = cached.coordinates
            else:
                _ASTAR_ALPHA_CACHE[cache_key] = candidate
                _ASTAR_ALPHA_CACHE.move_to_end(cache_key)
                while len(_ASTAR_ALPHA_CACHE) > _ASTAR_ALPHA_CACHE_CAPACITY:
                    _ASTAR_ALPHA_CACHE.popitem(last=False)
                coordinates = cached_coordinates
    else:
        coordinates = coordinate_cache

    return alpha, coordinates, time.perf_counter() - started, False


def _build_astar_heuristic(
    start_node: int,
    dest_node: int,
    weighted_adj: Mapping[int, Sequence[WeightedEdge]],
    scc_nodes: set[int],
    nodes: Mapping,
    diagnostics: _AStarDiagnostics | None = None,
) -> tuple[Callable[[int], float], float]:
    """Build a snapshot-specific admissible heuristic and return setup time.

    For every traversable edge e=(u,v), alpha is bounded by
    weight_seconds(e) / haversine(u,v). Immutable weighted snapshots reuse the
    validated bound and coordinate index across queries.
    """
    started = time.perf_counter()
    if not isinstance(weighted_adj, dict):
        raise ValueError("INVALID_ADJACENCY")
    alpha, coordinate_cache, alpha_seconds, cache_hit = _get_astar_alpha(
        start_node, dest_node, weighted_adj, scc_nodes, nodes
    )
    if diagnostics is not None:
        diagnostics.alpha_seconds += alpha_seconds
        diagnostics.alpha_cache_hits += int(cache_hit)

    goal_coordinate = coordinate_cache.get(dest_node)
    h_cache: dict[int, float] = {dest_node: 0.0}

    def heuristic(node: int) -> float:
        if node == dest_node or alpha == 0.0:
            return 0.0
        if node in h_cache:
            return h_cache[node]
        coordinate = coordinate_cache.get(node)
        if coordinate is None or goal_coordinate is None:
            raise ValueError("INVALID_ADJACENCY")
        distance = _haversine_m(
            coordinate[0], coordinate[1], goal_coordinate[0], goal_coordinate[1]
        )
        estimate = alpha * distance
        if not math.isfinite(estimate) or estimate < 0.0:
            raise ValueError("INVALID_HEURISTIC")
        h_cache[node] = estimate
        return estimate

    return heuristic, time.perf_counter() - started


def _reconstruct_astar_path(
    start_node: int,
    dest_node: int,
    predecessors: dict[int, tuple[int, WeightedEdge]],
) -> list[WeightedEdge]:
    """Reconstruct a path defensively, rejecting malformed predecessor chains."""
    path_edges: list[WeightedEdge] = []
    seen: set[int] = set()
    current = dest_node
    while current != start_node:
        if current in seen:
            raise ValueError("INVALID_PREDECESSOR_CHAIN")
        seen.add(current)
        predecessor = predecessors.get(current)
        if predecessor is None:
            raise ValueError("INVALID_PREDECESSOR_CHAIN")
        previous, edge = predecessor
        if edge.from_node != previous or edge.to_node != current:
            raise ValueError("INVALID_PREDECESSOR_CHAIN")
        path_edges.append(edge)
        current = previous
    path_edges.reverse()
    return path_edges


def _run_astar_search(
    start_node: int,
    dest_node: int,
    weighted_adj: Mapping[int, Sequence[WeightedEdge]],
    scc_nodes: set[int],
    heuristic: Callable[[int], float],
    diagnostics: _AStarDiagnostics | None = None,
) -> tuple[float, list[WeightedEdge], _AStarDiagnostics]:
    """Run the reopen-capable A* core with an injected heuristic."""
    stats = diagnostics if diagnostics is not None else _AStarDiagnostics()
    heuristic_before_search = stats.heuristic_seconds
    search_started = time.perf_counter()

    def checked_h(node: int) -> float:
        started = time.perf_counter()
        try:
            value = float(heuristic(node))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("INVALID_HEURISTIC") from exc
        finally:
            stats.heuristic_seconds += time.perf_counter() - started
        if not math.isfinite(value) or value < 0.0:
            raise ValueError("INVALID_HEURISTIC")
        return value

    try:
        if checked_h(dest_node) != 0.0:
            raise ValueError("INVALID_HEURISTIC")
        if start_node == dest_node:
            return 0.0, [], stats

        g_score: dict[int, float] = {start_node: 0.0}
        predecessors: dict[int, tuple[int, WeightedEdge]] = {}
        expanded_g: dict[int, float] = {}
        counter = 0
        start_h = checked_h(start_node)
        heap: list[tuple[float, float, int, int, float]] = [
            (start_h, -0.0, counter, start_node, 0.0)
        ]
        stats.heap_pushes += 1

        while heap:
            _f_score, _negative_g, _sequence, node, queued_g = heapq.heappop(heap)
            current_g = g_score.get(node)
            if current_g is None or queued_g != current_g:
                stats.stale_entries += 1
                continue

            if node == dest_node:
                path_edges = _reconstruct_astar_path(
                    start_node, dest_node, predecessors
                )
                return current_g, path_edges, stats

            previous_expansion = expanded_g.get(node)
            if previous_expansion is not None and current_g < previous_expansion:
                stats.reopened_nodes += 1
            expanded_g[node] = current_g
            stats.expanded_nodes += 1

            outgoing = weighted_adj.get(node, [])
            if not isinstance(outgoing, (list, tuple)):
                raise ValueError("INVALID_ADJACENCY")
            for edge in outgoing:
                if not isinstance(edge, WeightedEdge) or edge.from_node != node:
                    raise ValueError("INVALID_ADJACENCY")
                neighbor = edge.to_node
                try:
                    in_scc = neighbor in scc_nodes
                except TypeError as exc:
                    raise ValueError("INVALID_ADJACENCY") from exc
                if not in_scc:
                    continue

                try:
                    edge_cost = float(edge.weight_seconds)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError("INVALID_EDGE_COST") from exc
                if not math.isfinite(edge_cost) or edge_cost < 0.0:
                    raise ValueError("INVALID_EDGE_COST")

                tentative_g = current_g + edge_cost
                if not math.isfinite(tentative_g):
                    raise ValueError("INVALID_PATH_COST")
                if tentative_g < g_score.get(neighbor, float("inf")):
                    neighbor_h = checked_h(neighbor)
                    f_score = tentative_g + neighbor_h
                    if not math.isfinite(f_score):
                        raise ValueError("INVALID_PATH_COST")
                    g_score[neighbor] = tentative_g
                    predecessors[neighbor] = (node, edge)
                    counter += 1
                    heapq.heappush(
                        heap,
                        (f_score, -tentative_g, counter, neighbor, tentative_g),
                    )
                    stats.heap_pushes += 1

        raise ValueError("UNREACHABLE")
    finally:
        elapsed = time.perf_counter() - search_started
        in_search_heuristic = stats.heuristic_seconds - heuristic_before_search
        stats.search_seconds += max(0.0, elapsed - in_search_heuristic)


def _astar_with_diagnostics(
    start_node: int,
    dest_node: int,
    weighted_adj: Mapping[int, Sequence[WeightedEdge]],
    scc_nodes: set[int],
    nodes: Mapping,
    v_max_mps: float,
) -> tuple[float, list[WeightedEdge], _AStarDiagnostics]:
    """Internal A* entry point that retains diagnostics for benchmarks."""
    if start_node not in scc_nodes:
        raise ValueError("ORIGIN_OUTSIDE_SCC")
    if dest_node not in scc_nodes:
        raise ValueError("DESTINATION_OUTSIDE_SCC")
    if not isinstance(nodes, Mapping):
        raise ValueError("INVALID_NODE_MAP")
    if start_node not in nodes:
        raise ValueError("ORIGIN_NOT_IN_GRAPH")
    if dest_node not in nodes:
        raise ValueError("DESTINATION_NOT_IN_GRAPH")

    try:
        v_max = float(v_max_mps)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("INVALID_V_MAX_MPS") from exc
    if not math.isfinite(v_max) or v_max <= 0.0:
        raise ValueError("INVALID_V_MAX_MPS")
    if not isinstance(weighted_adj, dict):
        raise ValueError("INVALID_ADJACENCY")

    diagnostics = _AStarDiagnostics()
    heuristic, heuristic_setup_seconds = _build_astar_heuristic(
        start_node, dest_node, weighted_adj, scc_nodes, nodes, diagnostics
    )
    diagnostics.heuristic_seconds = heuristic_setup_seconds
    return _run_astar_search(
        start_node, dest_node, weighted_adj, scc_nodes, heuristic, diagnostics
    )


def astar(
    start_node: int,
    dest_node: int,
    weighted_adj: Mapping[int, Sequence[WeightedEdge]],
    scc_nodes: set[int],
    nodes: Mapping,
    v_max_mps: float,
) -> tuple[float, list[WeightedEdge]]:
    """Return an optimal non-negative-weight path using graph-derived A*.

    The legacy ``v_max_mps`` argument is retained and validated for API
    compatibility. The heuristic uses the actual weighted adjacency instead.
    """
    cost, path_edges, _diagnostics = _astar_with_diagnostics(
        start_node, dest_node, weighted_adj, scc_nodes, nodes, v_max_mps
    )
    return cost, path_edges


def reconstruct_path(path_edges: list[WeightedEdge]) -> list[dict]:
    """Convert WeightedEdge list to route path dicts."""
    path = []
    for we in path_edges:
        path.append({
            "segmentId": we.segment_id,
            "edge_type": we.edge_type,
            "parent_segment_id": we.parent_segment_id,
            "from_node": we.from_node,
            "to_node": we.to_node,
            "distance_m": we.distance_m,
            "speedLimit_kmh": we.speedLimit_kmh,
            "frc": we.frc,
            "streetName": we.streetName,
            "ratio": we.clipped_ratio,
            "weight_seconds": we.weight_seconds,
        })
    return path


def build_route_coordinates(
    path_edges: list[WeightedEdge],
    nodes: Mapping,
    geometry_store: RoadGeometryStore | None = None,
) -> list[list[float]]:
    """Build ordered ``[lat, lon]`` coordinates from road shapes when supplied.

    ``nodes`` maps ``node_id -> (lon, lat)``. A missing store retains the
    legacy node-only representation for non-serving callers; serving route
    generation supplies the validated sidecar store and raises on missing or
    misaligned geometry rather than fabricating road points.
    """
    if not path_edges:
        return []

    if geometry_store is None:
        coords: list[list[float]] = []
        start_coord = nodes.get(path_edges[0].from_node)
        if start_coord is not None:
            coords.append([start_coord[1], start_coord[0]])
        for we in path_edges:
            node_coord = nodes.get(we.to_node)
            if node_coord is not None:
                coords.append([node_coord[1], node_coord[0]])
        return coords

    coords = []
    for edge in path_edges:
        if edge.edge_type == "synthetic_reverse":
            segment_id = edge.parent_segment_id
            if segment_id is None:
                raise MissingRoadGeometryError(
                    f"Synthetic reverse edge {edge.edge_key} has no parent segment ID"
                )
        elif edge.edge_type == "observed":
            segment_id = edge.segment_id
        else:
            raise InvalidRoadGeometryError(
                f"Unsupported edge type {edge.edge_type!r} for edge {edge.edge_key}"
            )

        geometry = geometry_store.get(segment_id)
        if geometry is None:
            raise MissingRoadGeometryError(
                f"No original road geometry for segment {segment_id} "
                f"(edge {edge.from_node}->{edge.to_node})"
            )
        oriented = orient_geometry_for_edge(
            geometry, edge.from_node, edge.to_node, nodes
        )
        for point_index, (lon, lat) in enumerate(oriented):
            coordinate = [lat, lon]
            if coords and point_index == 0:
                previous_lon_lat = (coords[-1][1], coords[-1][0])
                if coordinate_distance_m(previous_lon_lat, (lon, lat)) <= 0.05:
                    continue
            coords.append(coordinate)
    return coords


def attach_endpoint_connectors(
    route_options: list[RouteResult],
    origin_actual: tuple[float, float],
    origin_snapped: tuple[float, float],
    origin_distance_m: float,
    destination_actual: tuple[float, float],
    destination_snapped: tuple[float, float],
    destination_distance_m: float,
) -> None:
    """Add explicit straight-line snap connectors to route geometry and metrics.

    Coordinates use ``(latitude, longitude)`` order. Connector distances are
    supplied by the API snap operation so they use the same haversine result
    that is returned as the snap distance. Connectors are not graph edges and
    receive no travel-time estimate.
    """
    endpoint_data = (
        ("origin", origin_actual, origin_snapped, origin_distance_m),
        ("destination", destination_snapped, destination_actual, destination_distance_m),
    )
    for result in route_options:
        connectors: list[dict[str, Any]] = []
        coordinates = [list(coord) for coord in result.route_coordinates]

        if not coordinates and (origin_distance_m > 0 or destination_distance_m > 0):
            coordinates = [list(origin_snapped)]

        for endpoint, start, end, distance_m in endpoint_data:
            if not math.isfinite(distance_m) or distance_m < 0:
                raise ValueError(f"Invalid {endpoint} snap distance")
            if distance_m == 0:
                continue
            connector = {
                "endpoint": endpoint,
                "type": "straight_line_snap_connector",
                "from_coordinate": [float(start[0]), float(start[1])],
                "to_coordinate": [float(end[0]), float(end[1])],
                "distance_m": float(distance_m),
                "travel_time_estimate_seconds": None,
                "road_routed": False,
            }
            connectors.append(connector)
            if endpoint == "origin":
                coordinates.insert(0, list(connector["from_coordinate"]))
            else:
                coordinates.append(list(connector["to_coordinate"]))

        result.origin_connector_distance_m = float(origin_distance_m)
        result.destination_connector_distance_m = float(destination_distance_m)
        result.total_displayed_distance_m = (
            result.total_distance_m + origin_distance_m + destination_distance_m
        )
        result.total_displayed_distance_km = result.total_displayed_distance_m / 1000.0
        result.geometry_connectors = connectors
        result.route_coordinates = coordinates


# ── Multi-route comparison objectives ───────────────────────────
def _fastest_edge_cost(we: WeightedEdge) -> float:
    """Predicted travel time using the existing traffic-weighted cost."""
    return we.weight_seconds


def _shortest_edge_cost(we: WeightedEdge) -> float:
    """Road distance in meters."""
    return we.distance_m


def _least_congested_edge_cost(we: WeightedEdge) -> float:
    """Cumulative predicted excess delay above free-flow time.

    free_flow_seconds = distance_m / (speed_limit_kmh / 3.6)
    cost = free_flow_seconds * (max(clipped_ratio - 1, 0) + 0.001)

    The 0.001 floor keeps every edge strictly positive while contributing
    negligible cost to uncongested segments.
    """
    if we.speedLimit_kmh <= 0 or we.distance_m <= 0:
        raise ValueError("INVALID_EDGE_COST")
    free_flow_seconds = we.distance_m / (we.speedLimit_kmh / 3.6)
    excess_ratio = max(we.clipped_ratio - 1.0, 0.0)
    return free_flow_seconds * (excess_ratio + 0.001)


ROUTE_OBJECTIVES = (
    ("fastest", "Fastest", "predicted_travel_time", "seconds",
     _fastest_edge_cost),
    ("shortest", "Shortest", "distance", "meters", _shortest_edge_cost),
    ("least_congested", "Least congested", "predicted_excess_delay",
     "excess_delay_seconds", _least_congested_edge_cost),
)


def generate_route_options(
    start_node: int,
    dest_node: int,
    graph: GraphArtifacts,
    weighted_adj: Mapping[int, Sequence[WeightedEdge]],
    departure_datetime: str = "",
    mode: str = "",
    geometry_store: RoadGeometryStore | None = None,
    diagnostics: dict[str, float] | None = None,
) -> list[RouteResult]:
    """Generate up to three unique route alternatives on one graph snapshot.

    Objectives are evaluated in order (Fastest, Shortest, Least congested) using
    the same weighted adjacency. Duplicate paths are identified by their edge
    sequence and omitted rather than fabricated.

    Displayed ETA always uses the original predicted travel-time weights
    (``weight_seconds``), regardless of the optimization objective. Each
    option's ``optimization_cost_unit`` describes the unit of
    ``optimization_cost``, while ETA and ``predicted_travel_time_seconds``
    always come from ``weight_seconds``.
    """
    options: list[RouteResult] = []
    seen_signatures: set[tuple[str, ...]] = set()
    search_seconds = 0.0
    metrics_seconds = 0.0
    geometry_seconds = 0.0

    for option_id, label, objective, cost_unit, cost_fn in ROUTE_OBJECTIVES:
        search_started = time.perf_counter()
        objective_cost, path_edges = dijkstra(
            start_node,
            dest_node,
            weighted_adj,
            graph.scc_nodes,
            cost_fn=cost_fn,
        )
        search_seconds += time.perf_counter() - search_started

        signature = tuple(we.edge_key for we in path_edges)
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)

        # ETA basis is ALWAYS the original predicted travel-time weight.
        predicted_time_seconds = sum(we.weight_seconds for we in path_edges)

        metrics_started = time.perf_counter()
        result = compute_route_metrics(
            path_edges,
            predicted_time_seconds,
            start_node,
            dest_node,
            departure_datetime,
            mode,
        )
        metrics_seconds += time.perf_counter() - metrics_started
        result.option_id = option_id
        result.label = label
        result.objective = objective
        result.optimization_cost = objective_cost
        result.optimization_cost_unit = cost_unit
        geometry_started = time.perf_counter()
        result.route_coordinates = build_route_coordinates(
            path_edges, graph.nodes, geometry_store
        )
        geometry_seconds += time.perf_counter() - geometry_started
        result.warnings.append(WEIGHT_SNAPSHOT_WARNING)
        options.append(result)

    if diagnostics is not None:
        diagnostics.update({
            "search_seconds": search_seconds,
            "metrics_seconds": metrics_seconds,
            "geometry_seconds": geometry_seconds,
        })

    return options


# ── R4.11–R4.13  Route metrics + contract ────────────────────────
def compute_route_metrics(
    path_edges: list[WeightedEdge],
    search_time: float,
    origin_node: int,
    dest_node: int,
    departure_datetime: str = "",
    mode: str = "",
) -> RouteResult:
    """Compute all route metrics per R4.11–R4.13."""
    # search_time is sum(edge.weight_seconds) along the path: the predicted
    # travel time before C0 calibration.
    predicted_time_seconds = search_time
    if not path_edges:
        return RouteResult(
            success=True,
            departure_datetime=departure_datetime,
            mode=mode,
            origin_node=origin_node,
            destination_node=dest_node,
            path=[],
            total_distance_m=0.0,
            total_distance_km=0.0,
            total_displayed_distance_m=0.0,
            total_displayed_distance_km=0.0,
            search_time_seconds=0.0,
            predicted_travel_time_seconds=0.0,
            reported_eta_seconds=0.0,
            reported_eta_minutes=0.0,
            weighted_mean_ratio=0.0,
            max_ratio=0.0,
            edge_count=0,
            observed_edge_count=0,
            synthetic_reverse_edge_count=0,
            warnings=["zero-length route (same node)"],
        )

    total_dist = sum(e.distance_m for e in path_edges)
    ratios = np.array([e.clipped_ratio for e in path_edges])

    # Weighted mean ratio (weighted by base free-flow time)
    base_times = np.array([e.distance_m / e.speedLimit_kmh for e in path_edges])
    weighted_mean = float(np.sum(base_times * ratios) / np.sum(base_times))
    max_ratio = float(np.max(ratios))

    n_observed = sum(1 for e in path_edges if e.edge_type == "observed")
    n_synthetic = sum(1 for e in path_edges if e.edge_type == "synthetic_reverse")

    reported_eta = search_time * C0

    return RouteResult(
        success=True,
        departure_datetime=departure_datetime,
        mode=mode,
        origin_node=origin_node,
        destination_node=dest_node,
        path=reconstruct_path(path_edges),
        total_distance_m=total_dist,
        total_distance_km=total_dist / 1000.0,
        total_displayed_distance_m=total_dist,
        total_displayed_distance_km=total_dist / 1000.0,
        search_time_seconds=search_time,
        predicted_travel_time_seconds=predicted_time_seconds,
        reported_eta_seconds=reported_eta,
        reported_eta_minutes=reported_eta / 60.0,
        weighted_mean_ratio=weighted_mean,
        max_ratio=max_ratio,
        edge_count=len(path_edges),
        observed_edge_count=n_observed,
        synthetic_reverse_edge_count=n_synthetic,
        warnings=[],
    )


def route(
    start_node: int,
    dest_node: int,
    departure_datetime: str,
    mode: str,
    graph: GraphArtifacts,
    weighted_adj: Mapping[int, Sequence[WeightedEdge]],
    method: str = "dijkstra",
    v_max_mps: float | None = None,
) -> RouteResult:
    """Main route query function per R4.13 contract.

    start_node and dest_node are graph node IDs.
    method: "dijkstra" (default) or "astar"
    v_max_mps: required when method="astar"
    Returns RouteResult with success=True/False.
    """
    warnings = []
    try:
        if method == "astar":
            if v_max_mps is None:
                raise ValueError("v_max_mps required for A*")
            search_time, path_edges = astar(
                start_node, dest_node, weighted_adj, graph.scc_nodes,
                graph.nodes, v_max_mps,
            )
        else:
            search_time, path_edges = dijkstra(
                start_node, dest_node, weighted_adj, graph.scc_nodes
            )
        result = compute_route_metrics(
            path_edges, search_time, start_node, dest_node,
            departure_datetime, mode,
        )
        # Static weight snapshot warning
        warnings.append(WEIGHT_SNAPSHOT_WARNING)
        result.warnings = warnings
        return result

    except ValueError as e:
        return RouteResult(
            success=False,
            reason=str(e),
            departure_datetime=departure_datetime,
            mode=mode,
            origin_node=start_node,
            destination_node=dest_node,
        )


# ── Convenience: load everything + one query ──────────────────────
def load_and_prepare(departure_datetime: str, mode: str):
    """Load graph + snapshot + build weighted adjacency. Returns (graph, weighted_edges, weighted_adj, snapshot_info)."""
    from predict_snapshot import predict_snapshot, ServingStack

    graph = load_graph()
    stack = ServingStack()
    snapshot, snap_info = predict_snapshot(departure_datetime, mode, stack=stack)

    weighted_edges = join_snapshot_and_weight(graph, snapshot)
    weighted_adj = build_weighted_adjacency(weighted_edges)

    return graph, weighted_edges, weighted_adj, snap_info
