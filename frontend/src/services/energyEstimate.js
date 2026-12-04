import { getVehicleCategoryForTravelMode } from './travelMode.js';

export const ENERGY_TYPE_DETAILS = Object.freeze({
  petrol: {
    label: 'Petrol',
    efficiencyUnit: 'km/L',
    priceUnit: 'INR/L',
    priceAmountUnit: 'L',
    consumptionUnit: 'L',
  },
  diesel: {
    label: 'Diesel',
    efficiencyUnit: 'km/L',
    priceUnit: 'INR/L',
    priceAmountUnit: 'L',
    consumptionUnit: 'L',
  },
  electric: {
    label: 'Electric',
    efficiencyUnit: 'kWh/100km',
    priceUnit: 'INR/kWh',
    priceAmountUnit: 'kWh',
    consumptionUnit: 'kWh',
  },
});

export const VEHICLE_CATEGORY_DETAILS = Object.freeze({
  motorcycle: { label: 'Motorcycle' },
  car: { label: 'Car' },
});

export function parseFiniteNumber(value) {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'string' || value.trim() === '') return null;

  const parsed = Number(value.trim());
  return Number.isFinite(parsed) ? parsed : null;
}

/** Select only the backend-calculated estimate matching the current profile. */
export function estimateEnergyForRoute(route, travelMode, energyType) {
  const vehicleCategory = getVehicleCategoryForTravelMode(travelMode);
  const details = ENERGY_TYPE_DETAILS[energyType];
  const graphDistance = parseFiniteNumber(route?.graphRoutedDistanceKm);
  if (!vehicleCategory || !details || graphDistance === null || graphDistance < 0) return null;

  const estimate = route?.energyEstimates?.[vehicleCategory]?.[energyType];
  if (
    !estimate
      || estimate.vehicleCategory !== vehicleCategory
      || estimate.energyType !== energyType
      || estimate.energyDistanceBasis !== 'graph_routed_distance_km'
      || estimate.isApproximate !== true
      || estimate.priceIsLive !== false
  ) return null;

  const efficiency = parseFiniteNumber(estimate.efficiency);
  const energyPriceInr = parseFiniteNumber(estimate.energyPriceInr);
  const energyConsumption = parseFiniteNumber(estimate.energyConsumption);
  const energyCostInr = parseFiniteNumber(estimate.energyCostInr);
  if (
    efficiency === null
      || efficiency <= 0
      || energyPriceInr === null
      || energyPriceInr < 0
      || energyConsumption === null
      || energyConsumption < 0
      || energyCostInr === null
      || energyCostInr < 0
      || estimate.efficiencyUnit !== details.efficiencyUnit
      || estimate.energyUnit !== details.consumptionUnit
      || estimate.priceUnit !== details.priceUnit
      || estimate.currency !== 'INR'
      || typeof estimate.referenceLocation !== 'string'
      || !estimate.referenceLocation.trim()
      || typeof estimate.estimateBasis !== 'string'
      || !estimate.estimateBasis.trim()
  ) return null;

  return {
    ...estimate,
    efficiency,
    energyPriceInr,
    energyConsumption,
    energyCostInr,
    source: 'backend',
  };
}

export function formatEnergyAmount(value, maximumFractionDigits = 2) {
  return new Intl.NumberFormat('en-IN', { maximumFractionDigits }).format(value);
}

export function formatRupees(value) {
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value);
}
