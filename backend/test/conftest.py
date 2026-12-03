"""Shared test fixtures for the TomTom test-isolation fix.

Provides ``FakeTomTomClient`` — a lightweight stand-in that satisfies the
TomTomClient protocol without making real network requests.

Also provides a module-scoped autouse fixture that automatically ensures the
FastAPI lifespan uses a ``FakeTomTomClient`` instead of a real ``TomTomClient``.
Any test that constructs ``TestClient(app)`` will therefore never make real
external TomTom requests, regardless of test execution order.
"""

from __future__ import annotations

import backend.api as _api_mod  # import once; factory will be rebound per fixture
import pytest


class FakeTomTomClient:
    """Fake TomTom client that never makes network requests.

    Satisfies the ``TomTomClient`` interface used by ``backend.api`` and
    ``backend.tomtom`` so that API tests work without any real TomTom
    connectivity.
    """

    def __init__(self) -> None:
        self.available = False
        self.closed = False
        self._query_calls: int = 0

    def get_flow_for_segments_concurrent(
        self,
        segment_ids: list[int],
        midpoints: dict[int, tuple[float, float]],
        max_queries: int = 80,
    ) -> dict[int, Any]:
        """Return an empty dict — no segments are queried."""
        self._query_calls += 1
        return {}

    def get_flow_for_segments(
        self,
        segment_ids: list[int],
        midpoints: dict[int, tuple[float, float]],
        max_queries: int = 80,
    ) -> dict[int, Any]:
        """Return an empty dict — no segments are queried."""
        return {}

    def close(self) -> None:
        """Close the (fake) HTTP client."""
        self.closed = True

    @property
    def queries(self) -> int:
        """Number of fake query calls recorded."""
        return self._query_calls


# ── Module-scoped autouse fixture ─────────────────────────────────────────
# This fixture runs once per test module, before the first test and after
# the last test. It replaces the factory so that TestClient(app) construction
# always injects a FakeTomTomClient, never a real TomTomClient.
# The original factory is saved and restored so production behaviour is
# unaffected when tests are not running.

_APPLICATION_STATE_ATTRS = (
    "_tomtom_client_factory",
    "_graph",
    "_stack",
    "_segment_midpoints",
    "_tomtom_client",
)


def _capture_application_state() -> dict[str, object]:
    """Capture the identity of every API global changed by the lifespan."""
    return {
        name: getattr(_api_mod, name)
        for name in _APPLICATION_STATE_ATTRS
    }


def _restore_application_state(state: dict[str, object]) -> None:
    """Restore the exact API globals captured before test startup."""
    for name, value in state.items():
        setattr(_api_mod, name, value)


def _assert_application_state_restored(state: dict[str, object]) -> None:
    unrestored = [
        name
        for name, value in state.items()
        if getattr(_api_mod, name) is not value
    ]
    assert not unrestored, f"Application globals were not restored: {unrestored}"


@pytest.fixture(scope="module", autouse=True)
def _ensure_fake_tomtom_client() -> None:
    """Use a fake TomTom client and restore all app globals after this module.

    The final assertion runs at module teardown, after TestClient has shut down,
    and verifies that pre-existing singleton state was preserved.
    """
    saved_state = _capture_application_state()
    try:
        _api_mod._tomtom_client_factory = lambda: FakeTomTomClient()  # type: ignore[assignment]
        yield
    finally:
        _restore_application_state(saved_state)
        _assert_application_state_restored(saved_state)
