"""Shared resolution for PredictRoute's manifest-relative runtime artifacts."""
from __future__ import annotations

import os
from pathlib import Path

ARTIFACT_DIR_ENV = "PREDICTROUTE_ARTIFACT_DIR"
DEFAULT_ARTIFACT_ROOT = Path(__file__).resolve().parent.parent


def resolve_artifact_root(artifact_root: str | os.PathLike[str] | None = None) -> Path:
    """Return the configured artifact root, preserving the local default.

    An explicit argument takes precedence over ``PREDICTROUTE_ARTIFACT_DIR``.
    With neither set, artifacts remain rooted at the repository directory, as
    they were before configurable paths were introduced.
    """
    configured_root = artifact_root
    if configured_root is None:
        configured_root = os.environ.get(ARTIFACT_DIR_ENV)

    if configured_root is None:
        return DEFAULT_ARTIFACT_ROOT
    if not str(configured_root).strip():
        raise ValueError(f"{ARTIFACT_DIR_ENV} is set but empty")

    return Path(configured_root).expanduser().resolve()


def artifact_path(
    relative_path: str | os.PathLike[str],
    artifact_root: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve a manifest-relative artifact path under one artifact root."""
    relative = Path(relative_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"Artifact path must be relative and stay under its root: {relative_path!r}")
    return resolve_artifact_root(artifact_root) / relative
