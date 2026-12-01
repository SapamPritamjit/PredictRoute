"""Manifest-based validation for PredictRoute runtime artifacts.

Validation streams file contents into SHA-256 and never deserializes models.
Run it manually with ``python -m backend.artifact_validation`` or let the API
run it once during process startup.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:  # Support both ``backend.*`` imports and legacy scripts run from backend/.
    from .artifact_paths import ARTIFACT_DIR_ENV, artifact_path, resolve_artifact_root
except ImportError:  # pragma: no cover - exercised by direct-script usage
    from artifact_paths import ARTIFACT_DIR_ENV, artifact_path, resolve_artifact_root

MANIFEST_PATH = Path(__file__).resolve().with_name("artifact_manifest.json")
_HASH_CHUNK_BYTES = 8 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class ArtifactValidationError(RuntimeError):
    """Raised when the manifest or a required artifact cannot be validated."""


@dataclass(frozen=True)
class ArtifactValidationReport:
    artifact_root: Path
    required_verified: tuple[str, ...]
    optional_verified: tuple[str, ...]
    optional_missing: tuple[str, ...]
    optional_issues: tuple[str, ...]


def _read_manifest(manifest_path: Path) -> list[dict[str, Any]]:
    try:
        with manifest_path.open(encoding="utf-8") as manifest_file:
            manifest = json.load(manifest_file)
    except (OSError, json.JSONDecodeError) as exc:
        raise ArtifactValidationError(
            f"Cannot read artifact manifest {manifest_path}: {exc}"
        ) from exc

    artifacts = manifest.get("artifacts") if isinstance(manifest, dict) else None
    if not isinstance(artifacts, list) or not artifacts:
        raise ArtifactValidationError(
            f"Artifact manifest {manifest_path} must contain a non-empty 'artifacts' list"
        )

    for index, entry in enumerate(artifacts):
        if not isinstance(entry, dict):
            raise ArtifactValidationError(
                f"Artifact manifest entry {index} must be an object"
            )
        relative_path = entry.get("path")
        if not isinstance(relative_path, str) or not relative_path:
            raise ArtifactValidationError(
                f"Artifact manifest entry {index} has no valid 'path'"
            )
        status = entry.get("status")
        if status not in ("required", "optional"):
            raise ArtifactValidationError(
                f"Artifact manifest entry {relative_path!r} has unsupported status {status!r}"
            )
        if type(entry.get("size_bytes")) is not int or entry["size_bytes"] < 0:
            raise ArtifactValidationError(
                f"Artifact manifest entry {relative_path!r} has invalid 'size_bytes'"
            )
        if not isinstance(entry.get("sha256"), str) or not _SHA256_RE.fullmatch(entry["sha256"]):
            raise ArtifactValidationError(
                f"Artifact manifest entry {relative_path!r} has invalid SHA-256"
            )

    return artifacts


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as artifact_file:
        while chunk := artifact_file.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_one(root: Path, entry: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return (failure, optional-missing-path) for one manifest entry."""
    relative_path = entry["path"]
    try:
        path = artifact_path(relative_path, root)
    except ValueError as exc:
        return f"invalid manifest path {relative_path!r}: {exc}", None

    if not path.is_file():
        if entry["status"] == "optional":
            return None, relative_path
        return f"missing required artifact: {relative_path}", None

    try:
        actual_size = path.stat().st_size
        if actual_size != entry["size_bytes"]:
            return (
                f"size mismatch for {relative_path}: expected {entry['size_bytes']} bytes, "
                f"found {actual_size} bytes",
                None,
            )
        actual_hash = _sha256(path)
    except OSError as exc:
        return f"could not read artifact {relative_path}: {exc}", None

    if actual_hash.lower() != entry["sha256"].lower():
        return (
            f"SHA-256 mismatch for {relative_path}: expected {entry['sha256']}, "
            f"found {actual_hash}",
            None,
        )
    return None, None


def validate_artifacts(
    artifact_root: str | Path | None = None,
    *,
    manifest_path: str | Path | None = None,
) -> ArtifactValidationReport:
    """Validate required artifacts and report missing/invalid optional ones.

    Required artifacts must all exist and match their manifest size and SHA-256
    or an :class:`ArtifactValidationError` is raised. Optional artifact issues
    are reported but do not block ordinary forecast startup.
    """
    try:
        root = resolve_artifact_root(artifact_root)
    except ValueError as exc:
        raise ArtifactValidationError(str(exc)) from exc
    manifest_file = Path(manifest_path) if manifest_path is not None else MANIFEST_PATH
    entries = _read_manifest(manifest_file)

    required_verified: list[str] = []
    optional_verified: list[str] = []
    optional_missing: list[str] = []
    optional_issues: list[str] = []
    required_failures: list[str] = []

    for entry in entries:
        failure, missing_optional = _validate_one(root, entry)
        path = entry["path"]
        if missing_optional is not None:
            optional_missing.append(missing_optional)
        elif failure is not None:
            if entry["status"] == "required":
                required_failures.append(failure)
            else:
                optional_issues.append(failure)
        elif entry["status"] == "required":
            required_verified.append(path)
        else:
            optional_verified.append(path)

    if required_failures:
        details = "\n".join(f"  - {failure}" for failure in required_failures)
        raise ArtifactValidationError(
            f"Required artifact validation failed for root {root}:\n{details}\n"
            f"Restore these files using the paths in {manifest_file}, or set "
            f"{ARTIFACT_DIR_ENV} to the directory containing that manifest-relative layout."
        )

    return ArtifactValidationReport(
        artifact_root=root,
        required_verified=tuple(required_verified),
        optional_verified=tuple(optional_verified),
        optional_missing=tuple(optional_missing),
        optional_issues=tuple(optional_issues),
    )


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate PredictRoute runtime artifacts")
    parser.add_argument(
        "--artifact-root",
        type=Path,
        help=f"artifact root (overrides ${ARTIFACT_DIR_ENV})",
    )
    args = parser.parse_args(argv)

    try:
        report = validate_artifacts(args.artifact_root)
    except ArtifactValidationError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"Artifact root: {report.artifact_root}")
    print(f"Validated required artifacts: {len(report.required_verified)}")
    print(f"Validated optional artifacts: {len(report.optional_verified)}")
    for path in report.optional_missing:
        print(f"Optional artifact missing (replay mode unavailable): {path}")
    for issue in report.optional_issues:
        print(f"Optional artifact warning: {issue}")
    if not report.optional_missing and not report.optional_issues:
        print("All manifest artifacts validated.")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(_main())
