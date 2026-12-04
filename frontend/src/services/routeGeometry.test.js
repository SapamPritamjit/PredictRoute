import assert from 'node:assert/strict';
import test from 'node:test';
import {
  positionsForRouteViewport,
  routeEndpointsFromResponse,
  routeGeometriesFromResponse,
  routeOptionsFromResponse,
} from './routeGeometry.js';

const origin = [28.6315, 77.2167];
const originSnap = [28.6314, 77.2168];
const roadPoint = [28.625, 77.221];
const destinationSnap = [28.6129, 77.2295];
const destination = [28.6128, 77.2296];

function routeOption(id, routeCoordinates, geometryConnectors = []) {
  return {
    id,
    route_coordinates: routeCoordinates,
    geometry_connectors: geometryConnectors,
  };
}

test('maps each FastAPI alternative without changing [lat, lon] order or path order', () => {
  const response = {
    route_options: [
      routeOption('fastest', [origin, originSnap, roadPoint, destinationSnap, destination]),
      routeOption('shortest', [origin, [28.63, 77.218], [28.62, 77.223], destination]),
    ],
  };

  const geometries = routeGeometriesFromResponse(response);

  assert.equal(geometries.length, 2);
  assert.deepEqual(geometries.map(({ id }) => id), ['fastest', 'shortest']);
  assert.deepEqual(geometries[0].positions, response.route_options[0].route_coordinates);
  assert.deepEqual(geometries[1].positions, response.route_options[1].route_coordinates);
  assert.notEqual(geometries[0].positions, response.route_options[0].route_coordinates);
  assert.deepEqual(geometries[0].roadPositions, response.route_options[0].route_coordinates);
});

test('separates only backend-declared endpoint connectors from road geometry', () => {
  const routeCoordinates = [origin, originSnap, roadPoint, destinationSnap, destination];
  const response = {
    route_options: [routeOption('fastest', routeCoordinates, [
      {
        endpoint: 'origin',
        from_coordinate: origin,
        to_coordinate: originSnap,
        road_routed: false,
      },
      {
        endpoint: 'destination',
        from_coordinate: destinationSnap,
        to_coordinate: destination,
        road_routed: false,
      },
    ])],
  };

  const [geometry] = routeGeometriesFromResponse(response);

  assert.deepEqual(geometry.positions, routeCoordinates);
  assert.deepEqual(geometry.roadPositions, [originSnap, roadPoint, destinationSnap]);
  assert.deepEqual(geometry.connectors, [
    { endpoint: 'origin', positions: [origin, originSnap] },
    { endpoint: 'destination', positions: [destinationSnap, destination] },
  ]);
  assert.deepEqual(routeCoordinates, response.route_options[0].route_coordinates);
});

test('does not treat mismatched connector metadata as a road-path segment', () => {
  const routeCoordinates = [origin, roadPoint, destination];
  const response = {
    route_options: [routeOption('fastest', routeCoordinates, [{
      endpoint: 'origin',
      from_coordinate: [28.63, 77.22],
      to_coordinate: origin,
      road_routed: false,
    }])],
  };

  const [geometry] = routeGeometriesFromResponse(response);

  assert.deepEqual(geometry.roadPositions, routeCoordinates);
  assert.deepEqual(geometry.connectors, []);
});

test('rejects an entire invalid alternative instead of drawing a misleading partial line', () => {
  const response = {
    route_options: [
      routeOption('fastest', [origin, [28.6, Number.NaN], destination]),
      routeOption('shortest', [origin, [28.62, 77.22], destination]),
      routeOption('', [origin, destination]),
    ],
  };

  assert.deepEqual(
    routeGeometriesFromResponse(response).map(({ id }) => id),
    ['shortest'],
  );
  assert.deepEqual(routeGeometriesFromResponse({ route_coordinates: [origin, destination] }), []);
});

test('provides the complete selected alternative for viewport framing', () => {
  const fastest = [origin, originSnap, roadPoint, destinationSnap, destination];
  const shortest = [origin, [28.62, 77.22], [28.615, 77.225], destination];
  const geometries = [
    { id: 'fastest', positions: fastest },
    { id: 'shortest', positions: shortest },
  ];
  const endpoints = { origin, destination };

  assert.deepEqual(positionsForRouteViewport(geometries, endpoints, 'fastest'), fastest);
  assert.deepEqual(positionsForRouteViewport(geometries, endpoints, 'shortest'), shortest);
  assert.deepEqual(positionsForRouteViewport(geometries, endpoints, 'invalid'), [origin, destination]);
});

test('uses actual API endpoint coordinates for route endpoint markers', () => {
  const response = {
    origin: {
      latitude: originSnap[0],
      longitude: originSnap[1],
      actual_latitude: origin[0],
      actual_longitude: origin[1],
    },
    destination: {
      latitude: destinationSnap[0],
      longitude: destinationSnap[1],
      actual_latitude: destination[0],
      actual_longitude: destination[1],
    },
  };

  assert.deepEqual(routeEndpointsFromResponse(response), { origin, destination });
  assert.equal(routeEndpointsFromResponse({ origin: { latitude: 28, longitude: 77 } }), null);
});

test('maps API route values without inventing unavailable metrics or geometry', () => {
  const response = {
    route_options: [
      {
        id: 'fastest',
        label: 'Fastest',
        objective: 'fastest',
        eta_minutes: 21,
        distance_km: 7.2,
        total_displayed_distance_km: 7.4,
      },
      {
        id: 'shortest',
        label: 'Shortest',
        objective: 'shortest',
        eta_minutes: null,
        distance_km: null,
      },
    ],
  };
  const geometries = [
    { id: 'fastest', roadPositions: [origin, roadPoint] },
  ];
  const options = routeOptionsFromResponse(response, geometries);

  assert.deepEqual(options.map((option) => ({
    id: option.id,
    name: option.name,
    etaMinutes: option.etaMinutes,
    distanceKm: option.distanceKm,
    graphRoutedDistanceKm: option.graphRoutedDistanceKm,
    backendEnergy: option.backendEnergy,
    geometryAvailable: option.geometryAvailable,
  })), [
    {
      id: 'fastest',
      name: 'Fastest',
      etaMinutes: 21,
      distanceKm: 7.4,
      graphRoutedDistanceKm: 7.2,
      backendEnergy: null,
      geometryAvailable: true,
    },
    {
      id: 'shortest',
      name: 'Shortest',
      etaMinutes: null,
      distanceKm: null,
      graphRoutedDistanceKm: null,
      backendEnergy: null,
      geometryAvailable: false,
    },
  ]);
});

test('preserves optional backend energy values but keeps graph distance connector-free', () => {
  const response = {
    route_options: [{
      id: 'fastest',
      distance_km: 5,
      graph_routed_distance_km: 5,
      total_displayed_distance_km: 5.4,
      energy_type: 'petrol',
      energy_consumption: 0.5,
      energy_unit: 'L',
      efficiency: 10,
      efficiency_unit: 'km/L',
      energy_price_inr: 100,
      energy_cost_inr: 50,
      energy_distance_basis: 'graph_routed_distance_km',
    }],
  };
  const [option] = routeOptionsFromResponse(response);

  assert.equal(option.distanceKm, 5.4);
  assert.equal(option.graphRoutedDistanceKm, 5);
  assert.deepEqual(option.backendEnergy, {
    energyType: 'petrol',
    energyConsumption: 0.5,
    energyCostInr: 50,
    energyUnit: 'L',
    efficiency: 10,
    efficiencyUnit: 'km/L',
    energyPriceInr: 100,
    energyDistanceBasis: 'graph_routed_distance_km',
  });
});

test('maps per-profile estimate assumptions and metadata without recomputing values', () => {
  const response = {
    route_options: [{
      id: 'fastest',
      graph_routed_distance_km: 12,
      total_displayed_distance_km: 13,
      energy_estimates: {
        motorcycle: {
          electric: {
            vehicle_category: 'motorcycle',
            energy_type: 'electric',
            energy_consumption: 0.48,
            energy_unit: 'kWh',
            efficiency: 4,
            efficiency_unit: 'kWh/100km',
            energy_price_inr: 8,
            price_unit: 'INR/kWh',
            currency: 'INR',
            reference_location: 'Delhi, India',
            estimate_basis: 'Approximate Delhi reference; not live.',
            price_is_live: false,
            is_approximate: true,
            energy_cost_inr: 3.84,
            energy_distance_basis: 'graph_routed_distance_km',
          },
        },
      },
    }],
  };
  const [option] = routeOptionsFromResponse(response);

  assert.equal(option.graphRoutedDistanceKm, 12);
  assert.equal(option.distanceKm, 13);
  assert.deepEqual(option.energyEstimates.motorcycle.electric, {
    vehicleCategory: 'motorcycle',
    energyType: 'electric',
    energyConsumption: 0.48,
    energyUnit: 'kWh',
    efficiency: 4,
    efficiencyUnit: 'kWh/100km',
    energyPriceInr: 8,
    priceUnit: 'INR/kWh',
    currency: 'INR',
    referenceLocation: 'Delhi, India',
    estimateBasis: 'Approximate Delhi reference; not live.',
    priceIsLive: false,
    isApproximate: true,
    energyCostInr: 3.84,
    energyDistanceBasis: 'graph_routed_distance_km',
  });
});
