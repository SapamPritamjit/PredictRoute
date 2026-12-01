"""End-to-end validation of the FastAPI /route endpoint.

Uses FastAPI TestClient with the ``_ensure_fake_tomtom_client`` autouse
fixture from ``conftest.py`` so that every test receives a ``FakeTomTomClient``
instead of a real ``TomTomClient``.  No external API calls are made.

Run with:  pytest backend/test/test_api_e2e.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from backend.api import app


# ── Helper ──────────────────────────────────────────────────────────
def _post(payload: dict) -> tuple[int, dict]:
    """POST to /route via TestClient and return (status_code, body)."""
    with TestClient(app) as client:
        resp = client.post("/route", json=payload)
        return resp.status_code, resp.json()


# ── DELHI TEST COORDINATES ────────────────────────────────────────
CONNAUGHT_PLACE = {"lat": 28.6315, "lon": 77.2167}
INDIA_GATE      = {"lat": 28.6129, "lon": 77.2295}
CHANDNI_CHOWK  = {"lat": 28.6506, "lon": 77.2303}
KAROL_BAGH     = {"lat": 28.6514, "lon": 77.1908}
SAFDARJUNG     = {"lat": 28.5687, "lon": 77.2062}


# ═══════════════════════════════════════════════════════════════
# SCENARIO 1: Normal daytime route (replay)
# ═══════════════════════════════════════════════════════════════
def test_01_normal_daytime():
    """1. Normal daytime route (replay, 10:00)"""
    payload = {
        "origin_lat": CONNAUGHT_PLACE["lat"], "origin_lon": CONNAUGHT_PLACE["lon"],
        "dest_lat": INDIA_GATE["lat"], "dest_lon": INDIA_GATE["lon"],
        "departure_datetime": "2024-08-27 10:00", "mode": "replay",
    }
    code, body = _post(payload)
    ok = (code == 200 and body.get("status") == "success"
          and body.get("distance_km", 0) > 0
          and body.get("eta_minutes", 0) > 0)
    detail = (f"distance={body.get('distance_km',0):.3f}km | "
              f"eta={body.get('eta_minutes',0):.1f}min | "
              f"mean_ratio={body.get('mean_ratio',0):.4f} | "
              f"edges={len(body.get('route', []))}")
    assert ok, detail


# ═══════════════════════════════════════════════════════════════
# SCENARIO 2: Morning rush (08:00)
# ═══════════════════════════════════════════════════════════════
def test_02_morning_rush():
    """2. Morning rush (08:00)"""
    payload = {
        "origin_lat": SAFDARJUNG["lat"], "origin_lon": SAFDARJUNG["lon"],
        "dest_lat": CONNAUGHT_PLACE["lat"], "dest_lon": CONNAUGHT_PLACE["lon"],
        "departure_datetime": "2024-08-27 08:00", "mode": "replay",
    }
    code, body = _post(payload)
    ok = (code == 200 and body.get("status") == "success"
          and body.get("distance_km", 0) > 0)
    assert ok, f"error={body.get('detail', body)}"


# ═══════════════════════════════════════════════════════════════
# SCENARIO 3: Evening rush (18:00)
# ═══════════════════════════════════════════════════════════════
def test_03_evening_rush():
    """3. Evening rush (18:00)"""
    payload = {
        "origin_lat": INDIA_GATE["lat"], "origin_lon": INDIA_GATE["lon"],
        "dest_lat": SAFDARJUNG["lat"], "dest_lon": SAFDARJUNG["lon"],
        "departure_datetime": "2024-08-28 18:00", "mode": "replay",
    }
    code, body = _post(payload)
    ok = (code == 200 and body.get("status") == "success"
          and body.get("distance_km", 0) > 0)
    assert ok, f"error={body.get('detail', body)}"


# ═══════════════════════════════════════════════════════════════
# SCENARIO 4: Night (23:00)
# ═══════════════════════════════════════════════════════════════
def test_04_night():
    """4. Night (23:00)"""
    payload = {
        "origin_lat": SAFDARJUNG["lat"], "origin_lon": SAFDARJUNG["lon"],
        "dest_lat": CONNAUGHT_PLACE["lat"], "dest_lon": CONNAUGHT_PLACE["lon"],
        "departure_datetime": "2024-08-29 23:00", "mode": "replay",
    }
    code, body = _post(payload)
    ok = (code == 200 and body.get("status") == "success"
          and body.get("distance_km", 0) > 0)
    assert ok, f"error={body.get('detail', body)}"


# ═══════════════════════════════════════════════════════════════
# SCENARIO 5: Forecast mode (2024-09-01)
# ═══════════════════════════════════════════════════════════════
def test_05_forecast():
    """5. Forecast mode (2024-09-01 14:00)"""
    payload = {
        "origin_lat": CONNAUGHT_PLACE["lat"], "origin_lon": CONNAUGHT_PLACE["lon"],
        "dest_lat": SAFDARJUNG["lat"], "dest_lon": SAFDARJUNG["lon"],
        "departure_datetime": "2024-09-01 14:00", "mode": "forecast",
    }
    code, body = _post(payload)
    ok = (code == 200 and body.get("status") == "success"
          and body.get("distance_km", 0) > 0)
    assert ok, f"error={body.get('detail', body)}"

    # 5b. Auto-resolved forecast (no mode specified)
    payload2 = {
        "origin_lat": CONNAUGHT_PLACE["lat"], "origin_lon": CONNAUGHT_PLACE["lon"],
        "dest_lat": SAFDARJUNG["lat"], "dest_lon": SAFDARJUNG["lon"],
        "departure_datetime": "2024-09-01 14:00",
    }
    code2, body2 = _post(payload2)
    ok2 = (code2 == 200 and body2.get("status") == "success")
    assert ok2, f"status={body2.get('status')} distance={body2.get('distance_km',0):.3f}km"


# ═══════════════════════════════════════════════════════════════
# SCENARIO 6: Invalid coordinates
# ═══════════════════════════════════════════════════════════════
def test_06_invalid_coords():
    """6a-f. Invalid coordinates return 422"""
    base = {
        "origin_lat": CONNAUGHT_PLACE["lat"], "origin_lon": CONNAUGHT_PLACE["lon"],
        "dest_lat": INDIA_GATE["lat"], "dest_lon": INDIA_GATE["lon"],
        "departure_datetime": "2024-08-27 10:00", "mode": "replay",
    }
    cases = [
        ("6a. Lat > 90",        {**base, "origin_lat": 91.0}),
        ("6b. Lat < -90",       {**base, "origin_lat": -91.0}),
        ("6c. Lon > 180",       {**base, "origin_lon": 181.0}),
        ("6d. Lon < -180",      {**base, "origin_lon": -181.0}),
        ("6e. Dest lat > 90",   {**base, "dest_lat": 95.0}),
        ("6f. Dest lon < -180", {**base, "dest_lon": -200.0}),
    ]
    for label, payload in cases:
        code, body = _post(payload)
        ok = code == 422
        assert ok, f"{label}: expected 422, got {code}, detail={body.get('detail', '')[:80]}"


# ═══════════════════════════════════════════════════════════════
# SCENARIO 7: Snap-radius violation
# ═══════════════════════════════════════════════════════════════
def test_07_snap_violation():
    """7a-c. Snap-radius violations return 400"""
    # 7a. Origin snap-radius (London)
    payload = {
        "origin_lat": 51.5074, "origin_lon": -0.1278,
        "dest_lat": CONNAUGHT_PLACE["lat"], "dest_lon": INDIA_GATE["lon"],
        "departure_datetime": "2024-08-27 10:00", "mode": "replay",
    }
    code, body = _post(payload)
    ok = code == 400 and "snap radius" in body.get("detail", "").lower()
    assert ok, f"7a: expected 400 with 'snap radius', got {code}, detail={body.get('detail', '')[:100]}"

    # 7b. Dest snap-radius (London)
    payload2 = {
        "origin_lat": CONNAUGHT_PLACE["lat"], "origin_lon": CONNAUGHT_PLACE["lon"],
        "dest_lat": 51.5074, "dest_lon": -0.1278,
        "departure_datetime": "2024-08-27 10:00", "mode": "replay",
    }
    code2, body2 = _post(payload2)
    ok2 = code2 == 400 and "snap radius" in body2.get("detail", "").lower()
    assert ok2, f"7b: expected 400 with 'snap radius', got {code2}, detail={body2.get('detail', '')[:100]}"

    # 7c. Origin snap-radius (ocean)
    payload3 = {
        "origin_lat": 0.0, "origin_lon": 70.0,
        "dest_lat": CONNAUGHT_PLACE["lat"], "dest_lon": INDIA_GATE["lon"],
        "departure_datetime": "2024-08-27 10:00", "mode": "replay",
    }
    code3, body3 = _post(payload3)
    ok3 = code3 == 400
    assert ok3, f"7c: expected 400, got {code3}, detail={body3.get('detail', '')[:100]}"


# ═══════════════════════════════════════════════════════════════
# SCENARIO 8: Invalid datetime / mode
# ═══════════════════════════════════════════════════════════════
def test_08_invalid_datetime():
    """8a-h. Invalid datetime / mode return 400 or 422"""
    base = {
        "origin_lat": CONNAUGHT_PLACE["lat"], "origin_lon": CONNAUGHT_PLACE["lon"],
        "dest_lat": INDIA_GATE["lat"], "dest_lon": INDIA_GATE["lon"],
    }
    cases = [
        ("8a. Garbage datetime",
         {**base, "departure_datetime": "not-a-date", "mode": "replay"}),
        ("8b. Timezone-aware datetime",
         {**base, "departure_datetime": "2024-08-27 10:00+05:30", "mode": "replay"}),
        ("8c. Non-hourly datetime",
         {**base, "departure_datetime": "2024-08-27 10:30", "mode": "replay"}),
        ("8d. Date before replay start",
         {**base, "departure_datetime": "2024-07-01 10:00", "mode": "replay"}),
        ("8e. Invalid mode string",
         {**base, "departure_datetime": "2024-08-27 10:00", "mode": "walking"}),
        ("8f. Replay on forecast date",
         {**base, "departure_datetime": "2024-09-05 10:00", "mode": "replay"}),
        ("8g. Forecast on replay date",
         {**base, "departure_datetime": "2024-08-27 10:00", "mode": "forecast"}),
    ]
    for label, payload in cases:
        code, body = _post(payload)
        ok = code in (400, 422)
        assert ok, f"{label}: expected 400 or 422, got {code}, detail={body.get('detail', '')[:80]}"


# ═══════════════════════════════════════════════════════════════
# SCENARIO 9: Response contract
# ═══════════════════════════════════════════════════════════════
def test_09_response_contract():
    """9. Response contract - all required fields present"""
    payload = {
        "origin_lat": CONNAUGHT_PLACE["lat"], "origin_lon": CONNAUGHT_PLACE["lon"],
        "dest_lat": INDIA_GATE["lat"], "dest_lon": INDIA_GATE["lon"],
        "departure_datetime": "2024-08-27 10:00", "mode": "replay",
    }
    code, body = _post(payload)
    required = [
        "status", "origin", "destination",
        "distance_km", "eta_minutes", "search_time_seconds",
        "mean_ratio", "max_ratio", "synthetic_reverse_edges",
        "origin_snap_distance_m", "destination_snap_distance_m",
        "warnings", "route",
    ]
    missing = [f for f in required if f not in body]
    assert code == 200 and len(missing) == 0, f"missing={missing}"

    sub_checks = []
    if not missing:
        for key in ("latitude", "longitude", "node_id"):
            if key not in body["origin"]:
                sub_checks.append(f"origin.{key}")
            if key not in body["destination"]:
                sub_checks.append(f"destination.{key}")
        if not isinstance(body["route"], list):
            sub_checks.append("route is not list")
        if body["route"]:
            edge = body["route"][0]
            for ek in ("segmentId", "edge_type", "distance_m",
                       "speedLimit_kmh", "ratio", "weight_seconds"):
                if ek not in edge:
                    sub_checks.append(f"route[0].{ek}")
    assert len(sub_checks) == 0, f"sub_issues={sub_checks}"


# ═══════════════════════════════════════════════════════════════
# SCENARIO 10: Determinism
# ═══════════════════════════════════════════════════════════════
def test_10_determinism():
    """10. Determinism - 3 runs produce identical results"""
    payload = {
        "origin_lat": INDIA_GATE["lat"], "origin_lon": INDIA_GATE["lon"],
        "dest_lat": CONNAUGHT_PLACE["lat"], "dest_lon": CONNAUGHT_PLACE["lon"],
        "departure_datetime": "2024-08-27 08:00", "mode": "replay",
    }
    runs = []
    for _ in range(3):
        code, body = _post(payload)
        if code == 200:
            runs.append(body)

    assert len(runs) >= 3, f"Only {len(runs)}/3 succeeded"

    fields = ["distance_km", "eta_minutes", "search_time_seconds",
              "mean_ratio", "max_ratio", "synthetic_reverse_edges"]
    diffs = []
    for f in fields:
        vals = [r[f] for r in runs]
        if not all(abs(v - vals[0]) < 1e-10 for v in vals):
            diffs.append(f"{f}: {vals}")

    seg_ids = [[e["segmentId"] for e in r["route"]] for r in runs]
    if not all(s == seg_ids[0] for s in seg_ids):
        diffs.append("route segment IDs differ")

    assert len(diffs) == 0, f"DIFFS: " + "; ".join(diffs)