"""Pure calculation module for vehicle energy estimation.

COMPLETELY INDEPENDENT — imports nothing from api.py, route.py, or any
FastAPI/ML/TomTom code. Accepts only primitive arguments and is testable
with synthetic data in complete isolation.
"""

import math


def calculate_energy(energy_type: str, efficiency: float, energy_price: float,
                     battery_capacity_kwh: float | None, distance_km: float) -> dict:
    """Calculate energy metrics for a given vehicle profile and distance.

    Performs FULL independent validation of all primitive inputs.
    No dependency on backend.api, backend.route, or any FastAPI/ML/TomTom code.

    Returns dict with consistent keys for all energy types:
    - energy_consumption: float — calculated consumption amount
    - energy_unit: str — "L", "kg", or "kWh" (backend-derived)
    - efficiency: float — user-provided value (unchanged)
    - efficiency_unit: str — "km/L", "km/kg", or "kWh/100km" (backend-derived)
    - energy_price_inr: float — user-provided price per consumption unit
    - energy_cost_inr: float — energy_consumption * energy_price
    - battery_percent_consumed: float or None — EV only when battery supplied

    Raises ValueError for any invalid input.
    """
    # ----- energy_type validation -----
    if energy_type not in ("petrol", "diesel", "cng", "electric"):
        raise ValueError(
            f"Unsupported energy_type: {energy_type!r}. "
            "Must be one of: petrol, diesel, cng, electric."
        )

    # ----- efficiency validation: finite and > 0 -----
    if isinstance(efficiency, bool):
        raise ValueError("efficiency must be a number, not a boolean")
    if not isinstance(efficiency, (int, float)):
        raise ValueError("efficiency must be a number")
    if not math.isfinite(efficiency):
        raise ValueError("efficiency must be finite")
    if efficiency <= 0:
        raise ValueError("efficiency must be greater than zero")

    # ----- energy_price validation: finite and nonnegative -----
    if isinstance(energy_price, bool):
        raise ValueError("energy_price must be a number, not a boolean")
    if not isinstance(energy_price, (int, float)):
        raise ValueError("energy_price must be a number")
    if not math.isfinite(energy_price):
        raise ValueError("energy_price must be finite")
    if energy_price < 0:
        raise ValueError("energy_price must be greater than or equal to zero")

    # ----- battery_capacity_kwh validation -----
    if battery_capacity_kwh is not None:
        if isinstance(battery_capacity_kwh, bool):
            raise ValueError("battery_capacity_kwh must be a number, not a boolean")
        if not isinstance(battery_capacity_kwh, (int, float)):
            raise ValueError("battery_capacity_kwh must be a number")
        if not math.isfinite(battery_capacity_kwh):
            raise ValueError("battery_capacity_kwh must be finite")
        if battery_capacity_kwh <= 0:
            raise ValueError("battery_capacity_kwh must be greater than zero when supplied")
        if energy_type != "electric":
            raise ValueError(
                "battery_capacity_kwh can only be supplied for electric vehicles"
            )

    # ----- distance_km validation: finite and nonnegative -----
    if isinstance(distance_km, bool):
        raise ValueError("distance_km must be a number, not a boolean")
    if not isinstance(distance_km, (int, float)):
        raise ValueError("distance_km must be a number")
    if not math.isfinite(distance_km):
        raise ValueError("distance_km must be finite")
    if distance_km < 0:
        raise ValueError("distance_km must be non-negative")

    # ----- zero distance special case -----
    if distance_km == 0:
        battery_percent = (
            0.0
            if (energy_type == "electric" and battery_capacity_kwh is not None and battery_capacity_kwh > 0)
            else None
        )
        return {
            "energy_consumption": 0.0,
            "energy_unit": _energy_unit(energy_type),
            "efficiency": efficiency,
            "efficiency_unit": _efficiency_unit(energy_type),
            "energy_price_inr": energy_price,
            "energy_cost_inr": 0.0,
            "battery_percent_consumed": battery_percent,
        }

    # ----- Petrol / Diesel -----
    if energy_type in ("petrol", "diesel"):
        consumption = distance_km / efficiency  # litres
        return {
            "energy_consumption": consumption,
            "energy_unit": "L",
            "efficiency": efficiency,
            "efficiency_unit": "km/L",
            "energy_price_inr": energy_price,
            "energy_cost_inr": consumption * energy_price,
            "battery_percent_consumed": None,
        }

    # ----- CNG -----
    if energy_type == "cng":
        consumption = distance_km / efficiency  # kg
        return {
            "energy_consumption": consumption,
            "energy_unit": "kg",
            "efficiency": efficiency,
            "efficiency_unit": "km/kg",
            "energy_price_inr": energy_price,
            "energy_cost_inr": consumption * energy_price,
            "battery_percent_consumed": None,
        }

    # ----- Electric -----
    if energy_type == "electric":
        # Efficiency is user-provided in kWh/100km
        # consumption = distance_km * efficiency / 100 (kWh)
        consumption = distance_km * efficiency / 100.0

        # battery_percent_consumed
        battery_percent = None
        if battery_capacity_kwh is not None and math.isfinite(battery_capacity_kwh) and battery_capacity_kwh > 0:
            energy_consumed_kwh = consumption  # already in kWh
            battery_percent = (energy_consumed_kwh / battery_capacity_kwh) * 100.0
            # Allow above 100%, never cap

        return {
            "energy_consumption": consumption,
            "energy_unit": "kWh",
            "efficiency": efficiency,
            "efficiency_unit": "kWh/100km",
            "energy_price_inr": energy_price,
            "energy_cost_inr": consumption * energy_price,
            "battery_percent_consumed": battery_percent,
        }

    # Should never reach here because of the validation at the top
    raise ValueError(f"Unsupported energy_type: {energy_type}")


def _energy_unit(energy_type: str) -> str:
    """Backend-derived consumption unit for the given energy_type."""
    return {"petrol": "L", "diesel": "L", "cng": "kg", "electric": "kWh"}[energy_type]


def _efficiency_unit(energy_type: str) -> str:
    """Backend-derived efficiency unit for the given energy_type."""
    return {
        "petrol": "km/L",
        "diesel": "km/L",
        "cng": "km/kg",
        "electric": "kWh/100km",
    }[energy_type]