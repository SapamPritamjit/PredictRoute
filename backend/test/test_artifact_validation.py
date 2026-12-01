from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from backend import artifact_paths, artifact_validation
from backend.artifact_validation import ArtifactValidationError, validate_artifacts


def _entry(path: str, status: str, contents: bytes) -> dict[str, object]:
    return {
        "path": path,
        "size_bytes": len(contents),
        "sha256": hashlib.sha256(contents).hexdigest(),
        "status": status,
        "required_for": "startup" if status == "required" else "replay mode",
    }


def _manifest(tmp_path: Path, artifacts: list[dict[str, object]]) -> Path:
    manifest = tmp_path / "artifact_manifest.json"
    manifest.write_text(json.dumps({"artifacts": artifacts}), encoding="utf-8")
    return manifest


def test_default_artifact_root_preserves_repository_layout(monkeypatch):
    monkeypatch.delenv(artifact_paths.ARTIFACT_DIR_ENV, raising=False)

    assert artifact_paths.resolve_artifact_root() == artifact_paths.DEFAULT_ARTIFACT_ROOT
    assert artifact_paths.artifact_path("cleaned/graph/nodes.pkl") == (
        artifact_paths.DEFAULT_ARTIFACT_ROOT / "cleaned" / "graph" / "nodes.pkl"
    )


def test_custom_artifact_root_resolution(monkeypatch, tmp_path):
    configured_root = tmp_path / "external-artifacts"
    explicit_root = tmp_path / "explicit-artifacts"
    monkeypatch.setenv(artifact_paths.ARTIFACT_DIR_ENV, str(configured_root))

    assert artifact_paths.resolve_artifact_root() == configured_root.resolve()
    assert artifact_paths.artifact_path("cleaned/lookups/forecast_base.parquet") == (
        configured_root.resolve() / "cleaned" / "lookups" / "forecast_base.parquet"
    )
    assert artifact_paths.resolve_artifact_root(explicit_root) == explicit_root.resolve()


def test_missing_required_artifact_fails_clearly(tmp_path, monkeypatch):
    root = tmp_path / "artifacts"
    root.mkdir()
    manifest_path = _manifest(
        tmp_path,
        [_entry("cleaned/graph/nodes.pkl", "required", b"expected nodes")],
    )
    monkeypatch.setattr(artifact_validation, "MANIFEST_PATH", manifest_path)

    with pytest.raises(ArtifactValidationError, match="missing required artifact") as exc_info:
        validate_artifacts(root)

    assert "cleaned/graph/nodes.pkl" in str(exc_info.value)
    assert artifact_paths.ARTIFACT_DIR_ENV in str(exc_info.value)


def test_corrupted_required_artifact_fails_hash_or_size_validation(tmp_path, monkeypatch):
    root = tmp_path / "artifacts"
    graph_dir = root / "cleaned" / "graph"
    graph_dir.mkdir(parents=True)
    expected = b"verified graph nodes"
    (graph_dir / "nodes.pkl").write_bytes(b"corrupted graph nodes")
    manifest_path = _manifest(
        tmp_path,
        [_entry("cleaned/graph/nodes.pkl", "required", expected)],
    )
    monkeypatch.setattr(artifact_validation, "MANIFEST_PATH", manifest_path)

    with pytest.raises(ArtifactValidationError) as exc_info:
        validate_artifacts(root)

    assert "cleaned/graph/nodes.pkl" in str(exc_info.value)
    assert "size mismatch" in str(exc_info.value) or "SHA-256 mismatch" in str(exc_info.value)


def test_missing_optional_replay_artifact_is_reported_without_failing(
    tmp_path, monkeypatch
):
    root = tmp_path / "artifacts"
    required_path = root / "cleaned" / "graph" / "nodes.pkl"
    required_path.parent.mkdir(parents=True)
    required_contents = b"graph nodes"
    required_path.write_bytes(required_contents)
    manifest_path = _manifest(
        tmp_path,
        [
            _entry("cleaned/graph/nodes.pkl", "required", required_contents),
            _entry(
                "cleaned/lookups/replay_features.parquet",
                "optional",
                b"optional replay data",
            ),
        ],
    )
    monkeypatch.setattr(artifact_validation, "MANIFEST_PATH", manifest_path)

    report = validate_artifacts(root)

    assert report.required_verified == ("cleaned/graph/nodes.pkl",)
    assert report.optional_missing == ("cleaned/lookups/replay_features.parquet",)
    assert report.optional_issues == ()


def test_successful_manifest_validation_checks_size_and_sha256(tmp_path, monkeypatch):
    root = tmp_path / "artifacts"
    contents_by_path = {
        "catboost_model.pkl": b"fixture model bytes; never deserialized",
        "cleaned/lookups/forecast_base.parquet": b"fixture forecast bytes",
        "cleaned/lookups/replay_features.parquet": b"fixture replay bytes",
    }
    for relative_path, contents in contents_by_path.items():
        target = root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents)

    manifest_path = _manifest(
        tmp_path,
        [
            _entry("catboost_model.pkl", "required", contents_by_path["catboost_model.pkl"]),
            _entry(
                "cleaned/lookups/forecast_base.parquet",
                "required",
                contents_by_path["cleaned/lookups/forecast_base.parquet"],
            ),
            _entry(
                "cleaned/lookups/replay_features.parquet",
                "optional",
                contents_by_path["cleaned/lookups/replay_features.parquet"],
            ),
        ],
    )
    monkeypatch.setattr(artifact_validation, "MANIFEST_PATH", manifest_path)

    report = validate_artifacts(root)

    assert report.artifact_root == root.resolve()
    assert report.required_verified == (
        "catboost_model.pkl",
        "cleaned/lookups/forecast_base.parquet",
    )
    assert report.optional_verified == ("cleaned/lookups/replay_features.parquet",)
    assert report.optional_missing == ()
    assert report.optional_issues == ()
