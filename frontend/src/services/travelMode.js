export const TRAVEL_MODES = [
  { id: 'car', label: 'Car', icon: 'car' },
  { id: 'motorcycle', label: 'Motorcycle', icon: 'motorcycle' },
  { id: 'bus', label: 'Bus', icon: 'bus' },
  { id: 'bicycle', label: 'Bicycle', icon: 'bicycle' },
  { id: 'walking', label: 'Walking', icon: 'walking' },
];

export const SUPPORTED_ROUTING_MODES = Object.freeze(['car']);

export const TRAVEL_MODE_VEHICLE_CATEGORIES = Object.freeze({
  car: 'car',
  motorcycle: 'motorcycle',
});

export function getVehicleCategoryForTravelMode(mode) {
  return TRAVEL_MODE_VEHICLE_CATEGORIES[mode] ?? null;
}

export function getEnergyEstimateNotice(mode) {
  if (getVehicleCategoryForTravelMode(mode)) return '';

  const label = TRAVEL_MODES.find((travelMode) => travelMode.id === mode)?.label ?? 'This travel mode';
  return `Energy estimates are unavailable for ${label.toLowerCase()} travel mode.`;
}

export function getTravelModeNotice(mode) {
  if (SUPPORTED_ROUTING_MODES.includes(mode)) return '';

  const label = TRAVEL_MODES.find((travelMode) => travelMode.id === mode)?.label ?? 'This option';
  return `${label} is a saved preference only. The routing engine currently calculates car routes only, so this selection will not change the route.`;
}
