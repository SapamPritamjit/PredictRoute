"""Tests for centralized route-energy defaults and estimates."""

import pytest

from backend.energy import (
    DEFAULT_ENERGY_PROFILES,
    energy_estimates_for_distance,
    get_energy_profile_defaults,
)


EXPECTED_PROFILES = {
    ("car", "petrol"): (15.0, "km/L", 95.0, "INR/L", "L"),
    ("car", "diesel"): (18.0, "km/L", 88.0, "INR/L", "L"),
    ("car", "electric"): (15.0, "kWh/100km", 8.0, "INR/kWh", "kWh"),
    ("motorcycle", "petrol"): (40.0, "km/L", 95.0, "INR/L", "L"),
    ("motorcycle", "electric"): (4.0, "kWh/100km", 8.0, "INR/kWh", "kWh"),
}


@pytest.mark.parametrize(
    ("category", "energy_type", "expected"),
    [(category, energy_type, expected) for (category, energy_type), expected in EXPECTED_PROFILES.items()],
)
def test_supported_profile_defaults_have_valid_units_and_delhi_metadata(
    category, energy_type, expected,
):
    efficiency, efficiency_unit, price, price_unit, _ = expected
    profile = get_energy_profile_defaults(category, energy_type)

    assert profile is not None
    assert profile["efficiency"] == efficiency
    assert profile["efficiency_unit"] == efficiency_unit
    assert profile["energy_price_inr"] == price
    assert profile["price_unit"] == price_unit
    assert profile["currency"] == "INR"
    assert profile["reference_location"] == "Delhi, India"
    assert profile["estimate_basis"]
    assert profile["price_is_live"] is False


def test_default_configuration_contains_only_the_five_supported_vehicle_profiles():
    assert {
        (category, energy_type)
        for category, energy_types in DEFAULT_ENERGY_PROFILES.items()
        for energy_type in energy_types
    } == set(EXPECTED_PROFILES)


@pytest.mark.parametrize("distance_km", [0.0, 12.5, 42.3])
def test_calculates_consumption_cost_and_metadata_for_all_profiles(distance_km):
    estimates = energy_estimates_for_distance(distance_km)

    assert set(estimates) == {"car", "motorcycle"}
    for (category, energy_type), (efficiency, efficiency_unit, price, price_unit, energy_unit) in EXPECTED_PROFILES.items():
        estimate = estimates[category][energy_type]
        consumption = distance_km * efficiency / 100 if energy_type == "electric" else distance_km / efficiency

        assert estimate["energy_consumption"] == pytest.approx(consumption)
        assert estimate["energy_cost_inr"] == pytest.approx(consumption * price)
        assert estimate["energy_unit"] == energy_unit
        assert estimate["efficiency"] == efficiency
        assert estimate["efficiency_unit"] == efficiency_unit
        assert estimate["energy_price_inr"] == price
        assert estimate["price_unit"] == price_unit
        assert estimate["energy_price_unit"] == price_unit
        assert estimate["currency"] == "INR"
        assert estimate["reference_location"] == "Delhi, India"
        assert estimate["estimate_basis"]
        assert estimate["price_is_live"] is False
        assert estimate["is_approximate"] is True
        assert estimate["energy_distance_basis"] == "graph_routed_distance_km"


def test_missing_or_invalid_profiles_are_unavailable_not_replaced():
    assert get_energy_profile_defaults("car", "petrol", profiles={}) is None
    assert energy_estimates_for_distance(10, profiles={}) == {}
    assert get_energy_profile_defaults("motorcycle", "diesel") is None

    invalid_profiles = {
        "car": {
            "petrol": {
                **DEFAULT_ENERGY_PROFILES["car"]["petrol"],
                "efficiency": 0,
            },
            "diesel": {
                **DEFAULT_ENERGY_PROFILES["car"]["diesel"],
                "energy_price_inr": float("nan"),
            },
            "electric": {
                **DEFAULT_ENERGY_PROFILES["car"]["electric"],
                "efficiency_unit": "km/L",
            },
        },
        "motorcycle": None,
    }
    assert get_energy_profile_defaults("car", "petrol", invalid_profiles) is None
    assert get_energy_profile_defaults("car", "diesel", invalid_profiles) is None
    assert get_energy_profile_defaults("car", "electric", invalid_profiles) is None
    assert get_energy_profile_defaults("motorcycle", "petrol", invalid_profiles) is None
    assert energy_estimates_for_distance(10, invalid_profiles) == {}
