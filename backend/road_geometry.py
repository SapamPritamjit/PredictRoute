"""Build and lazily read the original road geometries used by route rendering.

The source FeatureCollection is consumed one feature at a time. The generated
SQLite sidecar stores the original coordinate values as compact JSON and is
indexed by the observed segment ID; synthetic reverse edges reuse their
parent's geometry and are oriented against their own graph endpoints at route
construction time.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import pickle
import sqlite3
import tempfile
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

import pandas as pd

try:
    from .artifact_paths import artifact_path
except ImportError:  # pragma: no cover - direct-script compatibility
    from artifact_paths import artifact_path

GEOMETRY_SIDECAR_RELATIVE_PATH = "cleaned/graph/route_geometries.sqlite"
GEOMETRY_FORMAT_VERSION = "1"
DEFAULT_ENDPOINT_TOLERANCE_M = 25.0
_COORDINATE_DEDUP_TOLERANCE_M = 0.05
_JSON_CHUNK_BYTES = 1024 * 1024


class RoadGeometryError(RuntimeError):
    """Base class for missing, invalid, or misaligned road geometry."""


class GeometryArtifactError(RoadGeometryError):
    """The sidecar is unavailable or has an unsupported/corrupt format."""


class MissingRoadGeometryError(RoadGeometryError):
    """A routed edge has no source geometry in the sidecar."""


class InvalidRoadGeometryError(RoadGeometryError):
    """A geometry is empty, malformed, or contains invalid coordinates."""


class GeometryAlignmentError(RoadGeometryError):
    """A geometry's endpoints do not match the directed graph edge."""


class GeometryBuildError(RuntimeError):
    """The source data could not produce a complete, aligned sidecar."""

    def __init__(self, message: str, report: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.report = dict(report or {})


@dataclass(frozen=True)
class RoadGeometry:
    segment_id: int
    coordinates: tuple[tuple[float, float], ...]
    source_reversed_to_observed: bool


class _StreamingJSONReader:
    """Small incremental JSON reader that decodes one array item at a time."""

    def __init__(self, file_obj, chunk_bytes: int = _JSON_CHUNK_BYTES):
        self._file = file_obj
        self._chunk_bytes = chunk_bytes
        self._buffer = ""
        self._position = 0
        self._eof = False
        self._decoder = json.JSONDecoder()

    def _read_more(self) -> None:
        if self._position:
            self._buffer = self._buffer[self._position :]
            self._position = 0
        chunk = self._file.read(self._chunk_bytes)
        if chunk:
            self._buffer += chunk
        else:
            self._eof = True

    def _skip_whitespace(self) -> None:
        while True:
            while self._position < len(self._buffer) and self._buffer[self._position].isspace():
                self._position += 1
            if self._position < len(self._buffer) or self._eof:
                return
            self._read_more()

    def peek(self) -> str:
        self._skip_whitespace()
        if self._position >= len(self._buffer):
            raise ValueError("Unexpected end of GeoJSON")
        return self._buffer[self._position]

    def consume(self, expected: str) -> None:
        actual = self.peek()
        if actual != expected:
            raise ValueError(f"Expected {expected!r} in GeoJSON, found {actual!r}")
        self._position += 1

    def decode_value(self) -> Any:
        while True:
            self._skip_whitespace()
            try:
                value, end = self._decoder.raw_decode(self._buffer, self._position)
            except json.JSONDecodeError:
                if self._eof:
                    raise
                self._read_more()
                continue
            self._position = end
            return value


def iter_geojson_features(source_path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield GeoJSON feature objects without materializing the FeatureCollection."""
    with Path(source_path).open("r", encoding="utf-8") as source_file:
        reader = _StreamingJSONReader(source_file)
        reader.consume("{")
        first_key = True
        while True:
            if reader.peek() == "}":
                raise ValueError("GeoJSON FeatureCollection has no 'features' array")
            if not first_key:
                reader.consume(",")
            key = reader.decode_value()
            if not isinstance(key, str):
                raise ValueError("GeoJSON top-level keys must be strings")
            reader.consume(":")
            if key == "features":
                reader.consume("[")
                first_feature = True
                while True:
                    if reader.peek() == "]":
                        reader.consume("]")
                        return
                    if not first_feature:
                        reader.consume(",")
                    feature = reader.decode_value()
                    if not isinstance(feature, dict):
                        raise ValueError("GeoJSON features must be objects")
                    yield feature
                    first_feature = False
            reader.decode_value()  # Skip this top-level value incrementally.
            first_key = False


def _finite_coordinate_pair(position: Any) -> tuple[float, float] | None:
    if not isinstance(position, (list, tuple)) or len(position) < 2:
        return None
    lon, lat = position[0], position[1]
    if (
        isinstance(lon, bool)
        or isinstance(lat, bool)
        or not isinstance(lon, (int, float))
        or not isinstance(lat, (int, float))
        or not math.isfinite(float(lon))
        or not math.isfinite(float(lat))
    ):
        return None
    lon, lat = float(lon), float(lat)
    if not -180.0 <= lon <= 180.0 or not -90.0 <= lat <= 90.0:
        return None
    return lon, lat


def _validated_linestring_coordinates(geometry: Any) -> list[list[int | float]] | None:
    if not isinstance(geometry, dict) or geometry.get("type") != "LineString":
        return None
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list) or len(coordinates) < 2:
        return None
    for position in coordinates:
        if _finite_coordinate_pair(position) is None:
            return None
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            for value in position
        ):
            return None
    return coordinates


def _haversine_m(a: Sequence[float], b: Sequence[float]) -> float:
    lon1, lat1 = math.radians(float(a[0])), math.radians(float(a[1]))
    lon2, lat2 = math.radians(float(b[0])), math.radians(float(b[1]))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    hav = math.sin(dlat / 2.0) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2.0) ** 2
    return 2.0 * 6_371_000.0 * math.asin(min(1.0, math.sqrt(hav)))


def coordinate_distance_m(a: Sequence[float], b: Sequence[float]) -> float:
    """Return the endpoint distance for GeoJSON ``(lon, lat)`` coordinates."""
    return _haversine_m(a, b)


def _alignment_with_tolerance(
    coordinates: Sequence[Sequence[float]],
    from_coordinate: Sequence[float],
    to_coordinate: Sequence[float],
    tolerance_m: float,
) -> tuple[bool, float, float, bool]:
    start, end = coordinates[0], coordinates[-1]
    direct_from, direct_to = _haversine_m(start, from_coordinate), _haversine_m(end, to_coordinate)
    reverse_from, reverse_to = _haversine_m(end, from_coordinate), _haversine_m(start, to_coordinate)
    direct_valid = max(direct_from, direct_to) <= tolerance_m
    reverse_valid = max(reverse_from, reverse_to) <= tolerance_m
    if not direct_valid and not reverse_valid:
        return False, min(direct_from, reverse_from), min(direct_to, reverse_to), False
    if reverse_valid and (not direct_valid or reverse_from + reverse_to < direct_from + direct_to):
        return True, reverse_from, reverse_to, True
    return True, direct_from, direct_to, False


def orient_geometry_for_edge(
    geometry: RoadGeometry,
    from_node: int,
    to_node: int,
    nodes: Mapping[int, Sequence[float]],
    *,
    tolerance_m: float = DEFAULT_ENDPOINT_TOLERANCE_M,
) -> tuple[tuple[float, float], ...]:
    """Orient source coordinates to a directed graph edge after endpoint checks."""
    try:
        raw_from_coordinate = nodes[from_node]
        raw_to_coordinate = nodes[to_node]
    except KeyError as exc:
        raise GeometryAlignmentError(
            f"Graph node {exc.args[0]} is missing while orienting segment {geometry.segment_id}"
        ) from exc
    from_coordinate = _finite_coordinate_pair(raw_from_coordinate)
    to_coordinate = _finite_coordinate_pair(raw_to_coordinate)
    if from_coordinate is None or to_coordinate is None:
        raise GeometryAlignmentError(
            f"Graph edge {from_node}->{to_node} has invalid endpoint coordinates "
            f"while orienting segment {geometry.segment_id}"
        )
    if not math.isfinite(tolerance_m) or tolerance_m < 0:
        raise ValueError("tolerance_m must be finite and non-negative")

    aligned, from_error, to_error, reversed_to_match = _alignment_with_tolerance(
        geometry.coordinates, from_coordinate, to_coordinate, tolerance_m
    )
    if not aligned:
        raise GeometryAlignmentError(
            f"Segment {geometry.segment_id} endpoints miss directed edge "
            f"{from_node}->{to_node} (best endpoint errors "
            f"{from_error:.2f}m, {to_error:.2f}m; tolerance {tolerance_m:.2f}m)"
        )

    oriented = (
        tuple(reversed(geometry.coordinates))
        if reversed_to_match
        else geometry.coordinates
    )
    # Extraction allows bounded source-to-graph endpoint offsets. Normalize
    # only those two points so adjacent routed shapes meet exactly at junctions.
    return (from_coordinate, *oriented[1:-1], to_coordinate)


def _graph_endpoint_maps(graph_dir: Path):
    with (graph_dir / "nodes.pkl").open("rb") as nodes_file:
        nodes = pickle.load(nodes_file)
    edges = pd.read_csv(graph_dir / "edges.csv")
    required = {"segment_id", "from_node", "to_node", "edge_type", "parent_segment_id"}
    missing_columns = required - set(edges.columns)
    if missing_columns:
        raise GeometryBuildError(f"Graph edges are missing columns: {sorted(missing_columns)}")
    observed: dict[int, tuple[int, int]] = {}
    synthetic: list[tuple[int, int, int]] = []
    for row in edges.itertuples(index=False):
        edge_type = getattr(row, "edge_type")
        segment_id = int(getattr(row, "segment_id"))
        from_node = int(getattr(row, "from_node"))
        to_node = int(getattr(row, "to_node"))
        if edge_type == "observed":
            if segment_id in observed:
                raise GeometryBuildError(f"Duplicate observed graph segment ID {segment_id}")
            observed[segment_id] = (from_node, to_node)
        elif edge_type == "synthetic_reverse":
            parent = getattr(row, "parent_segment_id")
            if pd.isna(parent):
                synthetic.append((segment_id, from_node, to_node))
            else:
                synthetic.append((int(parent), from_node, to_node))
    return nodes, observed, synthetic


def _percentile(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    return float(pd.Series(values, dtype="float64").quantile(percentile))


def build_geometry_sidecar(
    source_geojson: str | Path,
    graph_dir: str | Path,
    output_path: str | Path,
    *,
    endpoint_tolerance_m: float = DEFAULT_ENDPOINT_TOLERANCE_M,
) -> dict[str, Any]:
    """Stream source geometries into a new SQLite sidecar after graph validation.

    The destination must not already exist. Failed extraction removes its
    temporary file and leaves existing graph/source artifacts untouched.
    """
    source_path = Path(source_geojson)
    graph_path = Path(graph_dir)
    output = Path(output_path)
    if not source_path.is_file():
        raise FileNotFoundError(source_path)
    if not graph_path.is_dir():
        raise FileNotFoundError(graph_path)
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite existing geometry sidecar: {output}")
    if not math.isfinite(endpoint_tolerance_m) or endpoint_tolerance_m < 0:
        raise ValueError("endpoint_tolerance_m must be finite and non-negative")

    nodes, observed_edges, synthetic_edges = _graph_endpoint_maps(graph_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_fd, temp_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=str(output.parent)
    )
    os.close(temp_fd)
    temp_path = Path(temp_name)

    total_features = 0
    linestring_features = 0
    invalid_geometry_count = 0
    duplicate_segment_ids: set[int] = set()
    seen_segment_ids: set[int] = set()
    inserted_segment_ids: set[int] = set()
    endpoint_by_segment: dict[int, tuple[tuple[float, float], tuple[float, float]]] = {}
    observed_errors: list[float] = []
    observed_orientation_reversed = 0
    alignment_issue_ids: set[int] = set()

    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(temp_path)
        with connection:
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute("PRAGMA page_size=4096")
            connection.execute(
                "CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE geometries ("
                "segment_id INTEGER PRIMARY KEY, "
                "coordinates_json TEXT NOT NULL, "
                "source_reversed_to_observed INTEGER NOT NULL, "
                "from_alignment_m REAL, to_alignment_m REAL"
                ")"
            )
            with connection:
                for feature in iter_geojson_features(source_path):
                    total_features += 1
                    properties = feature.get("properties")
                    if not isinstance(properties, dict) or "segmentId" not in properties:
                        continue
                    raw_segment_id = properties.get("segmentId")
                    if raw_segment_id is None or isinstance(raw_segment_id, bool):
                        invalid_geometry_count += 1
                        continue
                    try:
                        segment_id = int(raw_segment_id)
                    except (TypeError, ValueError, OverflowError):
                        invalid_geometry_count += 1
                        continue
                    if str(segment_id) != str(raw_segment_id).strip() and not isinstance(raw_segment_id, int):
                        invalid_geometry_count += 1
                        continue
                    duplicate_id = segment_id in seen_segment_ids
                    if duplicate_id:
                        duplicate_segment_ids.add(segment_id)
                    else:
                        seen_segment_ids.add(segment_id)
                    geometry = feature.get("geometry")
                    if isinstance(geometry, dict) and geometry.get("type") == "LineString":
                        linestring_features += 1
                    coordinates = _validated_linestring_coordinates(geometry)
                    if coordinates is None:
                        invalid_geometry_count += 1
                        continue
                    if duplicate_id:
                        continue

                    source_reversed = False
                    from_error = to_error = None
                    edge_nodes = observed_edges.get(segment_id)
                    if edge_nodes is not None:
                        from_node, to_node = edge_nodes
                        if from_node not in nodes or to_node not in nodes:
                            alignment_issue_ids.add(segment_id)
                            continue
                        aligned, from_error, to_error, source_reversed = _alignment_with_tolerance(
                            coordinates,
                            nodes[from_node],
                            nodes[to_node],
                            endpoint_tolerance_m,
                        )
                        if not aligned:
                            alignment_issue_ids.add(segment_id)
                            continue
                        observed_errors.extend((from_error, to_error))
                        observed_orientation_reversed += int(source_reversed)

                    encoded_coordinates = json.dumps(
                        coordinates,
                        separators=(",", ":"),
                        ensure_ascii=False,
                        allow_nan=False,
                    )
                    connection.execute(
                        "INSERT INTO geometries VALUES (?, ?, ?, ?, ?)",
                        (
                            segment_id,
                            encoded_coordinates,
                            int(source_reversed),
                            from_error,
                            to_error,
                        ),
                    )
                    inserted_segment_ids.add(segment_id)
                    endpoint_by_segment[segment_id] = (
                        (float(coordinates[0][0]), float(coordinates[0][1])),
                        (float(coordinates[-1][0]), float(coordinates[-1][1])),
                    )

            missing_observed_ids = set(observed_edges) - inserted_segment_ids
            synthetic_supported = 0
            synthetic_missing = 0
            synthetic_alignment_issues = 0
            synthetic_orientation_reversed = 0
            synthetic_errors: list[float] = []
            for parent_id, from_node, to_node in synthetic_edges:
                endpoints = endpoint_by_segment.get(parent_id)
                if endpoints is None:
                    synthetic_missing += 1
                    continue
                if from_node not in nodes or to_node not in nodes:
                    synthetic_alignment_issues += 1
                    continue
                endpoints_as_positions = [endpoints[0], endpoints[1]]
                aligned, from_error, to_error, reversed_to_edge = _alignment_with_tolerance(
                    endpoints_as_positions,
                    nodes[from_node],
                    nodes[to_node],
                    endpoint_tolerance_m,
                )
                if not aligned:
                    synthetic_alignment_issues += 1
                    continue
                synthetic_supported += 1
                synthetic_orientation_reversed += int(reversed_to_edge)
                synthetic_errors.extend((from_error, to_error))

            report: dict[str, Any] = {
                "source_geojson": str(source_path),
                "source_file_size_bytes": source_path.stat().st_size,
                "source_feature_count": total_features,
                "source_linestring_feature_count": linestring_features,
                "geometries_extracted": len(inserted_segment_ids),
                "invalid_geometry_count": invalid_geometry_count,
                "duplicate_segment_id_count": len(duplicate_segment_ids),
                "duplicate_segment_ids_sample": sorted(duplicate_segment_ids)[:20],
                "missing_observed_segment_count": len(missing_observed_ids),
                "missing_observed_segment_ids_sample": sorted(missing_observed_ids)[:20],
                "unmatched_source_segment_count": len(inserted_segment_ids - set(observed_edges)),
                "endpoint_alignment_issue_count": len(alignment_issue_ids),
                "endpoint_alignment_issue_ids_sample": sorted(alignment_issue_ids)[:20],
                "observed_edges_total": len(observed_edges),
                "observed_edges_supported": len(set(observed_edges) & inserted_segment_ids),
                "observed_source_reversed_count": observed_orientation_reversed,
                "synthetic_reverse_edges_total": len(synthetic_edges),
                "synthetic_reverse_edges_supported": synthetic_supported,
                "synthetic_reverse_edges_missing_parent_geometry": synthetic_missing,
                "synthetic_reverse_endpoint_alignment_issues": synthetic_alignment_issues,
                "synthetic_reverse_geometry_reversed_count": synthetic_orientation_reversed,
                "endpoint_tolerance_m": endpoint_tolerance_m,
                "observed_endpoint_alignment_m": {
                    "count": len(observed_errors),
                    "max": max(observed_errors) if observed_errors else None,
                    "p95": _percentile(observed_errors, 0.95),
                    "mean": (sum(observed_errors) / len(observed_errors)) if observed_errors else None,
                },
                "synthetic_endpoint_alignment_m": {
                    "count": len(synthetic_errors),
                    "max": max(synthetic_errors) if synthetic_errors else None,
                    "p95": _percentile(synthetic_errors, 0.95),
                    "mean": (sum(synthetic_errors) / len(synthetic_errors)) if synthetic_errors else None,
                },
            }
            failures = []
            if duplicate_segment_ids:
                failures.append(f"duplicate source segment IDs: {len(duplicate_segment_ids)}")
            if invalid_geometry_count:
                failures.append(f"invalid/empty geometries or IDs: {invalid_geometry_count}")
            if missing_observed_ids:
                failures.append(f"missing observed segment geometries: {len(missing_observed_ids)}")
            if alignment_issue_ids:
                failures.append(f"observed endpoint alignment failures: {len(alignment_issue_ids)}")
            if synthetic_missing:
                failures.append(f"synthetic reverse edges without parent geometry: {synthetic_missing}")
            if synthetic_alignment_issues:
                failures.append(f"synthetic reverse endpoint alignment failures: {synthetic_alignment_issues}")
            if failures:
                raise GeometryBuildError("; ".join(failures), report)

            metadata = {
                "format_version": GEOMETRY_FORMAT_VERSION,
                "source_basename": source_path.name,
                "geometry_count": str(len(inserted_segment_ids)),
                "observed_edge_count": str(report["observed_edges_supported"]),
                "synthetic_reverse_edge_count": str(synthetic_supported),
                "endpoint_tolerance_m": str(endpoint_tolerance_m),
            }
            connection.executemany(
                "INSERT INTO metadata (key, value) VALUES (?, ?)", metadata.items()
            )
            connection.commit()

        connection.close()
        connection = None
        os.replace(temp_path, output)
        report["sidecar_path"] = str(output)
        report["sidecar_size_bytes"] = output.stat().st_size
        digest = hashlib.sha256()
        with output.open("rb") as sidecar_file:
            for chunk in iter(lambda: sidecar_file.read(8 * 1024 * 1024), b""):
                digest.update(chunk)
        report["sidecar_sha256"] = digest.hexdigest()
        return report
    except Exception:
        if connection is not None:
            connection.close()
        temp_path.unlink(missing_ok=True)
        raise


class RoadGeometryStore:
    """Thread-safe lazy SQLite reader with a bounded decoded-geometry cache."""

    def __init__(self, sidecar_path: str | Path, *, cache_size: int = 8192):
        self.path = Path(sidecar_path)
        self._cache_size = max(0, int(cache_size))
        self._cache: OrderedDict[int, RoadGeometry | None] = OrderedDict()
        self._connection: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._validated = False

    def _open(self) -> sqlite3.Connection:
        if self._connection is not None:
            return self._connection
        if not self.path.is_file():
            raise GeometryArtifactError(f"Road geometry sidecar is missing: {self.path}")

        connection: sqlite3.Connection | None = None
        try:
            uri = self.path.resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, check_same_thread=False)
            connection.execute("PRAGMA query_only=ON")

            required_columns = {
                "metadata": {"key": "TEXT", "value": "TEXT"},
                "geometries": {
                    "segment_id": "INTEGER",
                    "coordinates_json": "TEXT",
                    "source_reversed_to_observed": "INTEGER",
                },
            }
            for table, required in required_columns.items():
                rows = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
                actual = {row[1]: str(row[2]).upper() for row in rows}
                missing = sorted(set(required) - set(actual))
                invalid_types = sorted(
                    column for column, expected_type in required.items()
                    if column in actual and actual[column] != expected_type
                )
                if missing or invalid_types:
                    details = []
                    if missing:
                        details.append(f"missing columns {missing}")
                    if invalid_types:
                        details.append(f"invalid column types {invalid_types}")
                    raise GeometryArtifactError(
                        f"Invalid road geometry sidecar schema in {self.path}: "
                        f"table {table!r} has {'; '.join(details)}"
                    )

            if not self._validated:
                row = connection.execute(
                    "SELECT value FROM metadata WHERE key = 'format_version'"
                ).fetchone()
                if row is None or row[0] != GEOMETRY_FORMAT_VERSION:
                    raise GeometryArtifactError(
                        f"Unsupported road geometry sidecar format: {self.path}"
                    )
                self._validated = True
            self._connection = connection
            return connection
        except RoadGeometryError:
            raise
        except (OSError, sqlite3.Error) as exc:
            raise GeometryArtifactError(
                f"Cannot open road geometry sidecar {self.path}: {exc}"
            ) from exc
        finally:
            if connection is not None and self._connection is not connection:
                connection.close()

    def get(self, segment_id: int) -> RoadGeometry | None:
        if isinstance(segment_id, bool):
            raise TypeError("segment_id must be an integer")
        try:
            key = int(segment_id)
        except (TypeError, ValueError, OverflowError) as exc:
            raise TypeError("segment_id must be an integer") from exc
        if key != segment_id:
            raise TypeError("segment_id must be an integer")
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            connection = self._open()
            try:
                row = connection.execute(
                    "SELECT coordinates_json, source_reversed_to_observed "
                    "FROM geometries WHERE segment_id = ?",
                    (key,),
                ).fetchone()
            except sqlite3.Error as exc:
                raise GeometryArtifactError(
                    f"Cannot read geometry for segment {key}: {exc}"
                ) from exc
            if row is None:
                geometry = None
            else:
                try:
                    raw_coordinates = json.loads(row[0])
                except (TypeError, json.JSONDecodeError) as exc:
                    raise InvalidRoadGeometryError(
                        f"Malformed coordinates for segment {key}"
                    ) from exc
                if not isinstance(raw_coordinates, list) or len(raw_coordinates) < 2:
                    raise InvalidRoadGeometryError(
                        f"Empty or invalid LineString for segment {key}"
                    )
                coordinate_pairs = []
                for position in raw_coordinates:
                    pair = _finite_coordinate_pair(position)
                    if pair is None:
                        raise InvalidRoadGeometryError(
                            f"Invalid coordinate range/value for segment {key}"
                        )
                    coordinate_pairs.append(pair)
                geometry = RoadGeometry(
                    segment_id=key,
                    coordinates=tuple(coordinate_pairs),
                    source_reversed_to_observed=bool(row[1]),
                )
            if self._cache_size:
                self._cache[key] = geometry
                self._cache.move_to_end(key)
                while len(self._cache) > self._cache_size:
                    self._cache.popitem(last=False)
            return geometry

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            self._validated = False
            self._cache.clear()


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract original road geometry sidecar")
    parser.add_argument("--graph-dir", type=Path, default=artifact_path("cleaned/graph"))
    parser.add_argument("--source", type=Path, help="override graph_metadata.json source_geojson")
    parser.add_argument(
        "--output",
        type=Path,
        default=artifact_path(GEOMETRY_SIDECAR_RELATIVE_PATH),
    )
    parser.add_argument("--endpoint-tolerance-m", type=float, default=DEFAULT_ENDPOINT_TOLERANCE_M)
    args = parser.parse_args(argv)

    source = args.source
    if source is None:
        with (args.graph_dir / "graph_metadata.json").open(encoding="utf-8") as metadata_file:
            metadata = json.load(metadata_file)
        source = Path(metadata["source_geojson"])
    try:
        report = build_geometry_sidecar(
            source,
            args.graph_dir,
            args.output,
            endpoint_tolerance_m=args.endpoint_tolerance_m,
        )
    except GeometryBuildError as exc:
        print(json.dumps({"error": str(exc), "report": exc.report}, indent=2))
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(_main())
