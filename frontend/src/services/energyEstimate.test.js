import assert from 'node:assert/strict';
import test from 'node:test';
import {
  ENERGY_TYPE_DETAILS,
  estimateEnergyForRoute,
  formatRupees,
} from './energyEstimate.js';

function estimate(vehicleCategory, energyType, overrides = {}) {
  const electric = energyType === 'electric';
  return {
    vehicleCategory,
    energyType,
    energyConsumption: 1,
    energyUnit: electric ? 'kWh' : 'L',
    efficiency: electric ? 15 : 15,
    efficiencyUnit: electric ? 'kWh/100km' : 'km/L',
    energyPriceInr: 95,
    priceUnit: electric ? 'INR/kWh' : 'INR/L',
    currency: 'INR',
    referenceLocation: 'Delhi, India',
    estimateBasis: 'Configured reference estimate; not live.',
    priceIsLive: false,
    isApproximate: true,
    energyCostInr: 95,
    energyDistanceBasis: 'graph_routed_distance_km',
    ...overrides,
  };
}

const routeWithEstimates = (overrides = {}) => ({
  graphRoutedDistanceKm: 10,
  energyEstimates: {
    car: {
      petrol: estimate('car', 'petrol'),
      diesel: estimate('car', 'diesel'),
      electric: estimate('car', 'electric', {
        energyConsumption: 1.5,
        energyPriceInr: 8,
        priceUnit: 'INR/kWh',
        energyCostInr: 12,
      }),
    },
    motorcycle: {
      petrol: estimate('motorcycle', 'petrol'),
      electric: estimate('motorcycle', 'electric', {
        efficiency: 4,
        energyConsumption: 0.4,
        energyPriceInr: 8,
        priceUnit: 'INR/kWh',
        energyCostInr: 3.2,
      }),
    },
  },
  ...overrides,
});

test('uses the exact backend estimate and metadata for each supported profile', () => {
  const route = routeWithEstimates();
  for (const [travelMode, energyType, expectedCategory] of [
    ['car', 'petrol', 'car'],
    ['car', 'diesel', 'car'],
    ['car', 'electric', 'car'],
    ['motorcycle', 'petrol', 'motorcycle'],
    ['motorcycle', 'electric', 'motorcycle'],
  ]) {
    const result = estimateEnergyForRoute(route, travelMode, energyType);
    assert.equal(result.vehicleCategory, expectedCategory);
    assert.equal(result.energyType, energyType);
    assert.equal(result.source, 'backend');
    assert.equal(result.isApproximate, true);
    assert.equal(result.priceIsLive, false);
    assert.equal(result.energyDistanceBasis, 'graph_routed_distance_km');
    assert.ok(result.estimateBasis.includes('not live'));
  }
});

test('uses the matching car and motorcycle petrol, diesel, and electric assumptions', () => {
  const route = routeWithEstimates();
  assert.equal(estimateEnergyForRoute(route, 'car', 'petrol').energyUnit, 'L');
  assert.equal(estimateEnergyForRoute(route, 'car', 'diesel').energyUnit, 'L');
  assert.equal(estimateEnergyForRoute(route, 'car', 'electric').energyUnit, 'kWh');
  assert.equal(estimateEnergyForRoute(route, 'motorcycle', 'petrol').energyUnit, 'L');
  assert.equal(estimateEnergyForRoute(route, 'motorcycle', 'electric').energyUnit, 'kWh');
  assert.equal(estimateEnergyForRoute(route, 'car', 'electric').efficiencyUnit, 'kWh/100km');
  assert.equal(estimateEnergyForRoute(route, 'motorcycle', 'electric').priceUnit, 'INR/kWh');
});

test('changing profile uses another returned backend estimate without changing route data', () => {
  const route = routeWithEstimates({
    etaMinutes: 12,
    objective: 'predicted_travel_time',
    optimizationCost: 1080,
  });
  const carPetrol = estimateEnergyForRoute(route, 'car', 'petrol');
  const carElectric = estimateEnergyForRoute(route, 'car', 'electric');
  const motorcycleElectric = estimateEnergyForRoute(route, 'motorcycle', 'electric');

  assert.equal(carPetrol.energyCostInr, 95);
  assert.equal(carElectric.energyConsumption, 1.5);
  assert.equal(carElectric.energyCostInr, 12);
  assert.equal(motorcycleElectric.energyCostInr, 3.2);
  assert.equal(route.etaMinutes, 12);
  assert.equal(route.objective, 'predicted_travel_time');
  assert.equal(route.optimizationCost, 1080);
});

test('bus, bicycle, and walking remain unavailable without a backend model', () => {
  for (const travelMode of ['bus', 'bicycle', 'walking']) {
    assert.equal(
      estimateEnergyForRoute(routeWithEstimates(), travelMode, 'petrol'),
      null,
    );
  }
});

test('missing, mismatched, incomplete, and invalid backend assumptions do not fall back locally', () => {
  const route = routeWithEstimates();
  assert.equal(estimateEnergyForRoute({ graphRoutedDistanceKm: 10 }, 'car', 'petrol'), null);
  assert.equal(estimateEnergyForRoute(routeWithEstimates({ graphRoutedDistanceKm: null }), 'car', 'petrol'), null);

  for (const invalid of [
    { ...estimate('car', 'petrol'), efficiency: 0 },
    { ...estimate('car', 'petrol'), energyPriceInr: -1 },
    { ...estimate('car', 'petrol'), energyConsumption: Number.NaN },
    { ...estimate('car', 'petrol'), energyDistanceBasis: 'total_displayed_distance_km' },
    { ...estimate('car', 'petrol'), priceIsLive: true },
    { ...estimate('car', 'petrol'), estimateBasis: '' },
  ]) {
    assert.equal(estimateEnergyForRoute(routeWithEstimates({
      energyEstimates: { car: { petrol: invalid } },
    }), 'car', 'petrol'), null);
  }
});

test('energy unit labels and currency formatting match the backend contract', () => {
  assert.equal(ENERGY_TYPE_DETAILS.petrol.consumptionUnit, 'L');
  assert.equal(ENERGY_TYPE_DETAILS.diesel.efficiencyUnit, 'km/L');
  assert.equal(ENERGY_TYPE_DETAILS.electric.consumptionUnit, 'kWh');
  assert.equal(ENERGY_TYPE_DETAILS.electric.priceUnit, 'INR/kWh');
  assert.match(formatRupees(0), /₹/);
});
