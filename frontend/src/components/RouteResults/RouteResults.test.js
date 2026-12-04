import assert from 'node:assert/strict';
import test, { after, before } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';

let server;
let RouteResults;

before(async () => {
  server = await createServer({
    configFile: fileURLToPath(new URL('../../../vite.config.js', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false },
    appType: 'custom',
    logLevel: 'error',
  });
  ({ default: RouteResults } = await server.ssrLoadModule('/components/RouteResults/RouteResults.jsx'));
});

after(async () => {
  await server?.close();
});

function profileEstimate(category, energyType, distanceKm) {
  const electric = energyType === 'electric';
  const efficiency = electric
    ? (category === 'car' ? 15 : 4)
    : (category === 'car' ? (energyType === 'diesel' ? 18 : 15) : 40);
  const energyPriceInr = electric ? 8 : energyType === 'diesel' ? 88 : 95;
  const energyConsumption = electric
    ? distanceKm * efficiency / 100
    : distanceKm / efficiency;
  return {
    vehicleCategory: category,
    energyType,
    energyConsumption,
    energyUnit: electric ? 'kWh' : 'L',
    efficiency,
    efficiencyUnit: electric ? 'kWh/100km' : 'km/L',
    energyPriceInr,
    priceUnit: electric ? 'INR/kWh' : 'INR/L',
    currency: 'INR',
    referenceLocation: 'Delhi, India',
    estimateBasis: 'Configured approximate Delhi reference; prices are not live.',
    priceIsLive: false,
    isApproximate: true,
    energyCostInr: energyConsumption * energyPriceInr,
    energyDistanceBasis: 'graph_routed_distance_km',
  };
}

function energyEstimates(distanceKm) {
  return {
    car: {
      petrol: profileEstimate('car', 'petrol', distanceKm),
      diesel: profileEstimate('car', 'diesel', distanceKm),
      electric: profileEstimate('car', 'electric', distanceKm),
    },
    motorcycle: {
      petrol: profileEstimate('motorcycle', 'petrol', distanceKm),
      electric: profileEstimate('motorcycle', 'electric', distanceKm),
    },
  };
}

const routes = [
  {
    id: 'fastest',
    name: 'Fastest',
    graphRoutedDistanceKm: 12,
    distanceKm: 13,
    distanceBasis: 'including connectors',
    geometryAvailable: true,
    color: '#008080',
    etaMinutes: 10,
    energyEstimates: energyEstimates(12),
  },
  {
    id: 'shortest',
    name: 'Shortest',
    graphRoutedDistanceKm: 24,
    distanceKm: 25,
    distanceBasis: 'including connectors',
    geometryAvailable: true,
    color: '#aa6600',
    etaMinutes: 12,
    energyEstimates: energyEstimates(24),
  },
];

function renderResults(travelMode = 'car', energyType = 'petrol') {
  return renderToStaticMarkup(React.createElement(RouteResults, {
    routes,
    selectedRouteId: 'fastest',
    resolvedPlaces: null,
    travelMode,
    energyProfile: { energyType },
    onEnergyProfileChange() {},
    onTravelModeChange() {},
    onNearbyCategoryToggle() {},
    onPoiRetry() {},
    onSelectRoute() {},
  }));
}

test('each route displays its backend consumption, cost, profile, and assumptions', () => {
  const markup = renderResults();

  assert.equal((markup.match(/class="route-option(?: is-selected)?"/g) ?? []).length, 2);
  assert.match(markup, /Approx\. 0\.8 L/);
  assert.match(markup, /₹76\.00 estimated cost/);
  assert.match(markup, /Approx\. 1\.6 L/);
  assert.match(markup, /₹152\.00 estimated cost/);
  assert.match(markup, /Vehicle profile: Car · Petrol/);
  assert.match(markup, /Efficiency assumption: 15 km\/L/);
  assert.match(markup, /Energy price assumption: ₹95\.00\/L · Delhi, India/);
  assert.match(markup, /energy prices are not live/);
  assert.match(markup, /Estimates use backend-provided reference efficiency and energy prices/);
  assert.doesNotMatch(markup, /aria-label="Efficiency/);
  assert.doesNotMatch(markup, /aria-label="Energy price/);
  assert.doesNotMatch(markup, /aria-label="Vehicle category/);
});

test('profile selection displays backend electric and motorcycle assumptions', () => {
  const markup = renderResults('motorcycle', 'electric');

  assert.match(markup, /aria-label="Results travel mode"/);
  assert.match(markup, /aria-label="Results energy type"/);
  assert.match(markup, /Vehicle profile: Motorcycle · Electric/);
  assert.match(markup, /Efficiency assumption: 4 kWh\/100km/);
  assert.match(markup, /Energy price assumption: ₹8\.00\/kWh/);
  assert.match(markup, /Approx\. 0\.48 kWh/);
  assert.match(markup, /₹3\.84 estimated cost/);
  assert.equal((markup.match(/class="route-option(?: is-selected)?"/g) ?? []).length, 2);
});

test('Bus, Bicycle, and Walking show unavailable estimates, not fabricated numbers', () => {
  for (const travelMode of ['bus', 'bicycle', 'walking']) {
    const markup = renderResults(travelMode, 'petrol');
    assert.match(markup, /Energy estimates are unavailable for this travel mode/);
    assert.doesNotMatch(markup, /Approx\. [\d.]+ L/);
    assert.doesNotMatch(markup, /Vehicle profile: /);
  }
});
