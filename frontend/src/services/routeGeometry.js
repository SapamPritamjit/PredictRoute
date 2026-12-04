const VALID_ENDPOINTS = new Set(['origin', 'destination']);
const COORDINATE_TOLERANCE = 1e-9;

function isLatLng(coordinate) {
  return Array.isArray(coordinate)
    && coordinate.length === 2
    && Number.isFinite(coordinate[0])
    && Number.isFinite(coordinate[1])
    && coordinate[0] >= -90
    && coordinate[0] <= 90
    && coordinate[1] >= -180
    && coordinate[1] <= 180;
}

function copyLine(coordinates) {
  if (!Array.isArray(coordinates) || coordinates.length < 2 || !coordinates.every(isLatLng)) {
    return null;
  }

  // FastAPI route coordinates are already ordered [latitude, longitude].
  return coordinates.map(([latitude, longitude]) => [latitude, longitude]);
}

function sameCoordinate(left, right) {
  return Math.abs(left[0] - right[0]) <= COORDINATE_TOLERANCE
    && Math.abs(left[1] - right[1]) <= COORDINATE_TOLERANCE;
}

function connectorForEndpoint(option, endpoint, positions) {
  if (!Array.isArray(option.geometry_connectors)) return null;

  const connector = option.geometry_connectors.find((candidate) => (
    candidate?.endpoint === endpoint
      && candidate.road_routed === false
      && isLatLng(candidate.from_coordinate)
      && isLatLng(candidate.to_coordinate)
  ));
  if (!connector) return null;

  const isOrigin = endpoint === 'origin';
  const fromIndex = isOrigin ? 0 : positions.length - 2;
  const toIndex = isOrigin ? 1 : positions.length - 1;
  if (
    !sameCoordinate(positions[fromIndex], connector.from_coordinate)
      || !sameCoordinate(positions[toIndex], connector.to_coordinate)
  ) {
    return null;
  }

  return {
    endpoint,
    positions: [
      [...connector.from_coordinate],
      [...connector.to_coordinate],
    ],
  };
}

/** Convert the existing FastAPI route_options contract into map-only geometry. */
export function routeGeometriesFromResponse(response) {
  if (!Array.isArray(response?.route_options)) return [];

  return response.route_options.flatMap((option) => {
    if (typeof option?.id !== 'string' || !option.id) return [];

    const positions = copyLine(option.route_coordinates);
    if (!positions) return [];

    const originConnector = connectorForEndpoint(option, 'origin', positions);
    const destinationConnector = connectorForEndpoint(option, 'destination', positions);
    const connectors = [originConnector, destinationConnector].filter(Boolean);
    const roadPositions = positions.slice(
      originConnector ? 1 : 0,
      destinationConnector ? -1 : undefined,
    );

    return [{
      id: option.id,
      positions,
      roadPositions,
      connectors,
    }];
  });
}

export function routeGeometriesForRoutes(routes, routeGeometries) {
  const routeIds = new Set(
    (Array.isArray(routes) ? routes : [])
      .map((route) => route?.id)
      .filter((id) => typeof id === 'string' && id),
  );
  return (Array.isArray(routeGeometries) ? routeGeometries : []).filter(
    (geometry) => routeIds.has(geometry?.id)
      && Array.isArray(geometry.positions)
      && geometry.positions.length >= 2,
  );
}

export function positionsForRouteViewport(routeGeometries, routeEndpoints, selectedRouteId) {
  const selectedGeometry = routeGeometries.find((geometry) => geometry.id === selectedRouteId);
  if (Array.isArray(selectedGeometry?.positions) && selectedGeometry.positions.length >= 2) {
    return selectedGeometry.positions;
  }
  return [routeEndpoints?.origin, routeEndpoints?.destination].filter(Boolean);
}

export function routeEndpointsFromResponse(response) {
  const actualPosition = (endpoint) => {
    const position = [endpoint?.actual_latitude, endpoint?.actual_longitude];
    return isLatLng(position) ? position : null;
  };
  const origin = actualPosition(response?.origin);
  const destination = actualPosition(response?.destination);

  if (!origin && !destination) return null;
  return { origin, destination };
}

const ROUTE_COLORS = ['#148b83', '#6d9fa1', '#d28a62'];

function finiteNonNegativeNumber(value) {
  return Number.isFinite(value) && value >= 0 ? value : null;
}

export function routeOptionsFromResponse(response, geometries = []) {
  if (!Array.isArray(response?.route_options)) return [];
  const roadGeometryIds = new Set(
    geometries
      .filter((geometry) => Array.isArray(geometry.roadPositions) && geometry.roadPositions.length >= 2)
      .map((geometry) => geometry.id),
  );

  return response.route_options.flatMap((option, index) => {
    if (typeof option?.id !== 'string' || !option.id) return [];

    const objective = typeof option.objective === 'string' ? option.objective : '';
    const name = typeof option.label === 'string' && option.label.trim()
      ? option.label.trim()
      : objective.trim() || `Route ${index + 1}`;
    const displayedDistance = finiteNonNegativeNumber(option.total_displayed_distance_km);
    const graphDistance = finiteNonNegativeNumber(option.graph_routed_distance_km)
      ?? finiteNonNegativeNumber(option.distance_km);
    const backendEnergyFields = [
      option.energy_consumption,
      option.energy_cost_inr,
      option.energy_unit,
      option.efficiency,
      option.efficiency_unit,
      option.energy_price_inr,
      option.energy_distance_basis,
    ];
    const hasBackendEnergy = backendEnergyFields.some((value) => value !== undefined);
    const energyEstimates = {};
    if (option.energy_estimates && typeof option.energy_estimates === 'object') {
      for (const [category, byEnergyType] of Object.entries(option.energy_estimates)) {
        if (!byEnergyType || typeof byEnergyType !== 'object' || Array.isArray(byEnergyType)) continue;
        const categoryEstimates = {};
        for (const [energyType, estimate] of Object.entries(byEnergyType)) {
          if (!estimate || typeof estimate !== 'object' || Array.isArray(estimate)) continue;
          categoryEstimates[energyType] = {
            vehicleCategory: estimate.vehicle_category,
            energyType: estimate.energy_type,
            energyConsumption: estimate.energy_consumption,
            energyUnit: estimate.energy_unit,
            efficiency: estimate.efficiency,
            efficiencyUnit: estimate.efficiency_unit,
            energyPriceInr: estimate.energy_price_inr,
            priceUnit: estimate.price_unit,
            currency: estimate.currency,
            referenceLocation: estimate.reference_location,
            estimateBasis: estimate.estimate_basis,
            priceIsLive: estimate.price_is_live,
            isApproximate: estimate.is_approximate,
            energyCostInr: estimate.energy_cost_inr,
            energyDistanceBasis: estimate.energy_distance_basis,
          };
        }
        if (Object.keys(categoryEstimates).length > 0) {
          energyEstimates[category] = categoryEstimates;
        }
      }
    }

    return [{
      id: option.id,
      name,
      objective,
      etaMinutes: finiteNonNegativeNumber(option.eta_minutes),
      distanceKm: displayedDistance ?? graphDistance,
      graphRoutedDistanceKm: graphDistance,
      distanceBasis: displayedDistance !== null ? 'including connectors' : 'road network only',
      energyEstimates: Object.keys(energyEstimates).length > 0 ? energyEstimates : null,
      backendEnergy: hasBackendEnergy ? {
        energyType: typeof option.energy_type === 'string' ? option.energy_type : null,
        energyConsumption: option.energy_consumption,
        energyCostInr: option.energy_cost_inr,
        energyUnit: option.energy_unit,
        efficiency: option.efficiency,
        efficiencyUnit: option.efficiency_unit,
        energyPriceInr: option.energy_price_inr,
        energyDistanceBasis: option.energy_distance_basis,
      } : null,
      geometryAvailable: roadGeometryIds.has(option.id),
      color: ROUTE_COLORS[index % ROUTE_COLORS.length],
    }];
  });
}
