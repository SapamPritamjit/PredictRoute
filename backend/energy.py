"""Pure calculation module for vehicle energy estimation.

COMPLETELY INDEPENDENT — imports nothing from api.py, route.py, or any
FastAPI/ML/TomTom code. Accepts only primitive arguments and is testable
with synthetic data in complete isolation.
"""

import math


# Approximate defaults live in one configuration table so they can be reviewed
# or replaced without changing route handlers. Prices are rounded Delhi
# reference assumptions, not live market or utility-tariff data. Efficiency
# figures are representative planning estimates, not claims about a specific
# vehicle's real-world mileage.
DEFAULT_ENERGY_PROFILES = {
    "car": {
        "petrol": {
            "efficiency": 15.0,
            "efficiency_unit": "km/L",
            "energy_price_inr": 95.0,
            "price_unit": "INR/L",
            "currency": "INR",
            "reference_location": "Delhi, India",
            "estimate_basis": (
                "Illustrative urban car efficiency; approximate rounded Delhi "
                "petrol reference price, configured locally and not live."
            ),
            "price_is_live": False,
        },
        "diesel": {
            "efficiency": 18.0,
            "efficiency_unit": "km/L",
            "energy_price_inr": 88.0,
            "price_unit": "INR/L",
            "currency": "INR",
            "reference_location": "Delhi, India",
            "estimate_basis": (
                "Illustrative urban car efficiency; approximate rounded Delhi "
                "diesel reference price, configured locally and not live."
            ),
            "price_is_live": False,
        },
        "electric": {
            "efficiency": 15.0,
            "efficiency_unit": "kWh/100km",
            "energy_price_inr": 8.0,
            "price_unit": "INR/kWh",
            "currency": "INR",
            "reference_location": "Delhi, India",
            "estimate_basis": (
                "Illustrative compact-car road energy use; approximate blended "
                "Delhi electricity reference price, not a live tariff."
            ),
            "price_is_live": False,
        },
    },
    "motorcycle": {
        "petrol": {
            "efficiency": 40.0,
            "efficiency_unit": "km/L",
            "energy_price_inr": 95.0,
            "price_unit": "INR/L",
            "currency": "INR",
            "reference_location": "Delhi, India",
            "estimate_basis": (
                "Illustrative urban motorcycle efficiency; approximate rounded "
                "Delhi petrol reference price, configured locally and not live."
            ),
            "price_is_live": False,
        },
        "electric": {
            "efficiency": 4.0,
            "efficiency_unit": "kWh/100km",
            "energy_price_inr": 8.0,
            "price_unit": "INR/kWh",
            "currency": "INR",
            "reference_location": "Delhi, India",
            "estimate_basis": (
                "Illustrative electric-motorcycle road energy use; approximate "
                "blended Delhi electricity reference price, not a live tariff."
            ),
            "price_is_live": False,
        },
    },
}

TRAVEL_MODE_VEHICLE_CATEGORIES = {
    "car": "car",
    "motorcycle": "motorcycle",
}


def _valid_profile(profile: object, energy_type: str) -> bool:
    if not isinstance(profile, dict):
        return False
    efficiency = profile.get("efficiency")
    price = profile.get("energy_price_inr")
    expected_efficiency_unit = "kWh/100km" if energy_type == "electric" else "km/L"
    expected_price_unit = "INR/kWh" if energy_type == "electric" else "INR/L"
    return (
        isinstance(efficiency, (int, float))
        and not isinstance(efficiency, bool)
        and math.isfinite(efficiency)
        and efficiency > 0
        and profile.get("efficiency_unit") == expected_efficiency_unit
        and isinstance(price, (int, float))
        and not isinstance(price, bool)
        and math.isfinite(price)
        and price >= 0
        and profile.get("price_unit") == expected_price_unit
        and isinstance(profile.get("currency"), str)
        and bool(profile["currency"].strip())
        and isinstance(profile.get("reference_location"), str)
        and bool(profile["reference_location"].strip())
        and isinstance(profile.get("estimate_basis"), str)
        and bool(profile["estimate_basis"].strip())
        and isinstance(profile.get("price_is_live"), bool)
    )


def get_energy_profile_defaults(
    vehicle_category: str,
    energy_type: str,
    profiles: dict | None = None,
) -> dict | None:
    """Return a validated copy of one configured profile, or ``None``.

    Passing ``profiles`` lets configuration validation be tested without
    mutating the centralized production defaults.
    """
    configured_profiles = DEFAULT_ENERGY_PROFILES if profiles is None else profiles
    if not isinstance(configured_profiles, dict):
        return None
    category_profiles = configured_profiles.get(vehicle_category)
    if not isinstance(category_profiles, dict):
        return None
    profile = category_profiles.get(energy_type)
    if not isinstance(profile, dict) or not _valid_profile(profile, energy_type):
        return None
    return profile.copy()


def energy_estimates_for_distance(
    distance_km: float,
    profiles: dict | None = None,
) -> dict[str, dict[str, dict]]:
    """Calculate every valid configured estimate for one graph route.

    Invalid or missing profiles are omitted rather than silently replaced by
    a different assumption. The API can then mark that selected estimate as
    unavailable while still returning any other valid profiles.
    """
    configured_profiles = DEFAULT_ENERGY_PROFILES if profiles is None else profiles
    estimates: dict[str, dict[str, dict]] = {}
    if not isinstance(configured_profiles, dict):
        return estimates
    for category, energy_types in configured_profiles.items():
        if not isinstance(energy_types, dict):
            continue
        for energy_type in energy_types:
            profile = get_energy_profile_defaults(category, energy_type, configured_profiles)
            if profile is None:
                continue
            try:
                calculation = calculate_energy(
                    energy_type=energy_type,
                    efficiency=profile["efficiency"],
                    energy_price=profile["energy_price_inr"],
                    battery_capacity_kwh=None,
                    distance_km=distance_km,
                )
            except (KeyError, TypeError, ValueError):
                continue
            estimate = {
                **profile,
                **calculation,
                "vehicle_category": category,
                "energy_type": energy_type,
                "energy_price_unit": profile["price_unit"],
                "energy_distance_basis": "graph_routed_distance_km",
                "is_approximate": True,
            }
            estimates.setdefault(category, {})[energy_type] = estimate
    return estimates


def calculate_energy(energy_type: str, efficiency: float, energy_price: float,
                     battery_capacity_kwh: float | None, distance_km: float) -> dict:
    """Calculate energy metrics for a given vehicle profile and distance.

    Performs FULL independent validation of all primitive inputs.
    No dependency on backend.api, backend.route, or any FastAPI/ML/TomTom code.

    Returns dict with consistent keys for all energy types:
    - energy_consumption: float — calculated consumption amount
    - energy_unit: str — "L", "kg", or "kWh" (backend-derived)
    - efficiency: float — supplied/configured value (unchanged)
    - efficiency_unit: str — "km/L", "km/kg", or "kWh/100km" (backend-derived)
    - energy_price_inr: float — supplied/configured price per consumption unit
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
        # Electric efficiency is expressed in kWh/100km.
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