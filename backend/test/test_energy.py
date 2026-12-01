"""Pure unit tests for backend.energy.calculate_energy().

Tests use synthetic distances only — no graph, no model, no network.
"""

import math
import pytest
from backend.energy import calculate_energy


class TestPetrolDiesel:
    def test_petrol_basic(self):
        # 12.5 km at 12 km/L = 1.041667 L
        result = calculate_energy("petrol", 12.0, 97.0, None, 12.5)
        assert result["energy_consumption"] == pytest.approx(12.5 / 12.0)
        assert result["energy_unit"] == "L"
        assert result["efficiency_unit"] == "km/L"
        assert result["energy_cost_inr"] == pytest.approx((12.5 / 12.0) * 97.0)
        assert result["battery_percent_consumed"] is None

    def test_diesel_basic(self):
        result = calculate_energy("diesel", 10.0, 90.0, None, 10.0)
        assert result["energy_consumption"] == pytest.approx(1.0)
        assert result["energy_unit"] == "L"
        assert result["efficiency_unit"] == "km/L"

    def test_zero_distance(self):
        result = calculate_energy("petrol", 12.0, 97.0, None, 0.0)
        assert result["energy_consumption"] == 0.0
        assert result["energy_cost_inr"] == 0.0
        assert result["battery_percent_consumed"] is None

    def test_zero_price(self):
        result = calculate_energy("petrol", 12.0, 0.0, None, 12.5)
        assert result["energy_consumption"] == pytest.approx(12.5 / 12.0)
        assert result["energy_cost_inr"] == 0.0

    def test_negative_price_rejected(self):
        with pytest.raises(ValueError, match="energy_price must be greater than or equal to zero"):
            calculate_energy("petrol", 12.0, -5.0, None, 12.5)

    def test_negative_efficiency_rejected(self):
        with pytest.raises(ValueError, match="efficiency must be greater than zero"):
            calculate_energy("petrol", -1.0, 97.0, None, 12.5)

    def test_zero_efficiency_rejected(self):
        with pytest.raises(ValueError, match="efficiency must be greater than zero"):
            calculate_energy("petrol", 0.0, 97.0, None, 12.5)

    def test_nan_efficiency_rejected(self):
        with pytest.raises(ValueError, match="efficiency must be finite"):
            calculate_energy("petrol", float("nan"), 97.0, None, 12.5)

    def test_inf_efficiency_rejected(self):
        with pytest.raises(ValueError, match="efficiency must be finite"):
            calculate_energy("petrol", float("inf"), 97.0, None, 12.5)

    def test_negative_distance_rejected(self):
        with pytest.raises(ValueError, match="distance_km must be non-negative"):
            calculate_energy("petrol", 12.0, 97.0, None, -1.0)

    def test_battery_for_petrol_rejected(self):
        with pytest.raises(ValueError, match="battery_capacity_kwh can only be supplied for electric vehicles"):
            calculate_energy("petrol", 12.0, 97.0, 50.0, 12.5)


class TestCNG:
    def test_cng_basic(self):
        # 14.2 km at 4.4 km/kg = 3.227273 kg
        result = calculate_energy("cng", 4.4, 75.0, None, 14.2)
        assert result["energy_consumption"] == pytest.approx(14.2 / 4.4)
        assert result["energy_unit"] == "kg"
        assert result["efficiency_unit"] == "km/kg"
        assert result["energy_cost_inr"] == pytest.approx((14.2 / 4.4) * 75.0)
        assert result["battery_percent_consumed"] is None

    def test_zero_distance(self):
        result = calculate_energy("cng", 4.4, 75.0, None, 0.0)
        assert result["energy_consumption"] == 0.0
        assert result["energy_cost_inr"] == 0.0

    def test_battery_for_cng_rejected(self):
        with pytest.raises(ValueError, match="battery_capacity_kwh can only be supplied for electric vehicles"):
            calculate_energy("cng", 4.4, 75.0, 10.0, 14.2)


class TestElectric:
    def test_ev_basic(self):
        # 8.3 km at 4.2 kWh/100km = 0.3486 kWh
        result = calculate_energy("electric", 4.2, 10.0, 40.0, 8.3)
        expected_consumption = 8.3 * 4.2 / 100.0
        assert result["energy_consumption"] == pytest.approx(expected_consumption)
        assert result["energy_unit"] == "kWh"
        assert result["efficiency_unit"] == "kWh/100km"
        assert result["energy_cost_inr"] == pytest.approx(expected_consumption * 10.0)
        assert result["battery_percent_consumed"] == pytest.approx((expected_consumption / 40.0) * 100.0)

    def test_ev_without_battery(self):
        result = calculate_energy("electric", 4.2, 10.0, None, 8.3)
        expected_consumption = 8.3 * 4.2 / 100.0
        assert result["energy_consumption"] == pytest.approx(expected_consumption)
        assert result["energy_cost_inr"] == pytest.approx(expected_consumption * 10.0)
        assert result["battery_percent_consumed"] is None

    def test_zero_distance_with_battery(self):
        result = calculate_energy("electric", 4.2, 10.0, 40.0, 0.0)
        assert result["energy_consumption"] == 0.0
        assert result["energy_cost_inr"] == 0.0
        assert result["battery_percent_consumed"] == 0.0

    def test_zero_distance_without_battery(self):
        result = calculate_energy("electric", 4.2, 10.0, None, 0.0)
        assert result["energy_consumption"] == 0.0
        assert result["energy_cost_inr"] == 0.0
        assert result["battery_percent_consumed"] is None

    def test_battery_above_100_percent(self):
        # 100 km at 4.2 kWh/100km with 1 kWh battery = 4.2 kWh consumed = 420%
        result = calculate_energy("electric", 4.2, 10.0, 1.0, 100.0)
        expected_consumption = 100.0 * 4.2 / 100.0
        assert result["energy_consumption"] == pytest.approx(4.2)
        assert result["battery_percent_consumed"] == pytest.approx(420.0)  # Not capped

    def test_zero_price(self):
        result = calculate_energy("electric", 4.2, 0.0, 40.0, 8.3)
        expected_consumption = 8.3 * 4.2 / 100.0
        assert result["energy_consumption"] == pytest.approx(expected_consumption)
        assert result["energy_cost_inr"] == 0.0

    def test_negative_efficiency_rejected(self):
        with pytest.raises(ValueError, match="efficiency must be greater than zero"):
            calculate_energy("electric", -1.0, 10.0, 40.0, 8.3)

    def test_nan_efficiency_rejected(self):
        with pytest.raises(ValueError, match="efficiency must be finite"):
            calculate_energy("electric", float("nan"), 10.0, 40.0, 8.3)

    def test_inf_battery_rejected(self):
        with pytest.raises(ValueError, match="battery_capacity_kwh must be finite"):
            calculate_energy("electric", 4.2, 10.0, float("inf"), 8.3)

    def test_negative_battery_rejected(self):
        with pytest.raises(ValueError, match="battery_capacity_kwh must be greater than zero when supplied"):
            calculate_energy("electric", 4.2, 10.0, -5.0, 8.3)

    def test_zero_battery_rejected(self):
        with pytest.raises(ValueError, match="battery_capacity_kwh must be greater than zero when supplied"):
            calculate_energy("electric", 4.2, 10.0, 0.0, 8.3)

    def test_nan_price_rejected(self):
        with pytest.raises(ValueError, match="energy_price must be finite"):
            calculate_energy("electric", 4.2, float("nan"), 40.0, 8.3)

    def test_inf_price_rejected(self):
        with pytest.raises(ValueError, match="energy_price must be finite"):
            calculate_energy("electric", 4.2, float("inf"), 40.0, 8.3)


    def test_invalid_energy_type(self):
        with pytest.raises(ValueError, match="Unsupported energy_type"):
            calculate_energy("hydrogen", 4.2, 10.0, None, 8.3)

    def test_non_numeric_type_efficiency(self):
        with pytest.raises(ValueError):
            calculate_energy("electric", "invalid", 10.0, 40.0, 8.3)

    def test_non_numeric_type_price(self):
        with pytest.raises(ValueError):
            calculate_energy("electric", 4.2, "invalid", 40.0, 8.3)

    # ----- Boolean validation tests -----
    def test_boolean_efficiency_rejected(self):
        with pytest.raises(ValueError, match="efficiency must be a number, not a boolean"):
            calculate_energy("electric", True, 10.0, 40.0, 8.3)

    def test_boolean_efficiency_false_rejected(self):
        with pytest.raises(ValueError, match="efficiency must be a number, not a boolean"):
            calculate_energy("electric", False, 10.0, 40.0, 8.3)

    def test_boolean_price_rejected(self):
        with pytest.raises(ValueError, match="energy_price must be a number, not a boolean"):
            calculate_energy("electric", 4.2, True, 40.0, 8.3)

    def test_boolean_price_false_rejected(self):
        with pytest.raises(ValueError, match="energy_price must be a number, not a boolean"):
            calculate_energy("electric", 4.2, False, 40.0, 8.3)

    def test_boolean_battery_capacity_rejected(self):
        with pytest.raises(ValueError, match="battery_capacity_kwh must be a number, not a boolean"):
            calculate_energy("electric", 4.2, 10.0, True, 8.3)

    def test_boolean_battery_capacity_false_rejected(self):
        with pytest.raises(ValueError, match="battery_capacity_kwh must be a number, not a boolean"):
            calculate_energy("electric", 4.2, 10.0, False, 8.3)

    def test_boolean_distance_rejected(self):
        with pytest.raises(ValueError, match="distance_km must be a number, not a boolean"):
            calculate_energy("electric", 4.2, 10.0, 40.0, True)

    def test_boolean_distance_false_rejected(self):
        with pytest.raises(ValueError, match="distance_km must be a number, not a boolean"):
            calculate_energy("electric", 4.2, 10.0, 40.0, False)


class TestReturnStructure:
    """Verify all energy types return the same set of keys."""

    def test_all_return_same_keys(self):
        keys = set(calculate_energy("petrol", 12.0, 97.0, None, 10.0).keys())
        for et in ("diesel", "cng", "electric"):
            assert set(calculate_energy(et, 10.0, 10.0, None, 10.0).keys()) == keys

    def test_keys_are_correct(self):
        result = calculate_energy("petrol", 12.0, 97.0, None, 10.0)
        expected_keys = {
            "energy_consumption",
            "energy_unit",
            "efficiency",
            "efficiency_unit",
            "energy_price_inr",
            "energy_cost_inr",
            "battery_percent_consumed",
        }
        assert set(result.keys()) == expected_keys


class TestMathematicalConsistency:
    """Verify calculations match the mathematical examples from the plan."""

    def test_petrol_example(self):
        # Petrol: 12.5 km, 12 km/L, ₹97/L → 1.041667 L, ₹101.0417
        result = calculate_energy("petrol", 12.0, 97.0, None, 12.5)
        assert result["energy_consumption"] == pytest.approx(12.5 / 12.0)
        assert result["energy_cost_inr"] == pytest.approx((12.5 / 12.0) * 97.0)

    def test_cng_example(self):
        # CNG: 14.2 km, 4.4 km/kg, ₹75/kg → 3.227273 kg, ₹242.0455
        result = calculate_energy("cng", 4.4, 75.0, None, 14.2)
        assert result["energy_consumption"] == pytest.approx(14.2 / 4.4)
        assert result["energy_cost_inr"] == pytest.approx((14.2 / 4.4) * 75.0)

    def test_ev_example(self):
        # EV: 8.3 km, 4.2 kWh/100km, ₹10/kWh, 40 kWh → 0.3486 kWh, ₹3.486, 0.8715%
        result = calculate_energy("electric", 4.2, 10.0, 40.0, 8.3)
        expected_consumption = 8.3 * 4.2 / 100.0
        assert result["energy_consumption"] == pytest.approx(expected_consumption)
        assert result["energy_cost_inr"] == pytest.approx(expected_consumption * 10.0)
        assert result["battery_percent_consumed"] == pytest.approx((expected_consumption / 40.0) * 100.0)