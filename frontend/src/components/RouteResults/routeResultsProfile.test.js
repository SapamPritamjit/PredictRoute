import assert from 'node:assert/strict';
import test, { after, before } from 'node:test';
import React from 'react';
import { readFileSync } from 'node:fs';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';

const appSource = readFileSync(new URL('../../App.jsx', import.meta.url), 'utf8');
const resultsSource = readFileSync(new URL('./RouteResults.jsx', import.meta.url), 'utf8');

let server;
let RoutePlanner;
let RouteResults;

before(async () => {
  server = await createServer({
    configFile: fileURLToPath(new URL('../../../vite.config.js', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false },
    appType: 'custom',
    logLevel: 'error',
  });
  ({ default: RoutePlanner } = await server.ssrLoadModule('/components/RoutePlanner/RoutePlanner.jsx'));
  ({ default: RouteResults } = await server.ssrLoadModule('/components/RouteResults/RouteResults.jsx'));
});

after(async () => {
  await server?.close();
});

function renderPlanner(travelMode = 'car') {
  return renderToStaticMarkup(React.createElement(RoutePlanner, {
    expanded: true,
    origin: 'Connaught Place',
    destination: 'India Gate',
    originPlace: null,
    destinationPlace: null,
    travelMode,
    energyProfile: { energyType: 'petrol' },
    onEnergyProfileChange() {},
    nearbyCategories: [],
    onLocationChange() {},
    onLocationSelect() {},
    onSwap() {},
    onTravelModeChange() {},
    onNearbyCategoryToggle() {},
    onFindRoute() {},
    onEdit() {},
  }));
}

test('the initial planner keeps Travel Mode and Energy Type but no manual defaults or category selector', () => {
  const markup = renderPlanner();
  const modeIndex = markup.indexOf('aria-label="Travel mode"');
  const energyTypeIndex = markup.indexOf('aria-label="Energy type"');
  const findRouteIndex = markup.indexOf('Find route');

  assert.ok(modeIndex >= 0);
  assert.ok(energyTypeIndex > modeIndex);
  assert.ok(findRouteIndex > energyTypeIndex);
  assert.doesNotMatch(markup, /aria-label="Efficiency/);
  assert.doesNotMatch(markup, /aria-label="Energy price/);
  assert.doesNotMatch(markup, /aria-label="Vehicle category/);
});

test('planner keeps the energy-type selector visible for unsupported modes', () => {
  const markup = renderPlanner('walking');
  assert.match(markup, /aria-label="Energy type"/);
  assert.match(markup, /Energy estimates are unavailable for walking travel mode/);
});

test('route results select matching returned profile estimates without requesting routes', () => {
  assert.match(appSource, /travelMode: state\.travelMode,[\s\S]*energyType: state\.energyProfile\.energyType/);
  assert.match(resultsSource, /estimateEnergyForRoute\(route, travelMode, energyProfile\.energyType\)/);
  assert.match(resultsSource, /onTravelModeChange/);
  assert.match(resultsSource, /onEnergyProfileChange/);
  assert.doesNotMatch(resultsSource, /requestRoute|fetch\(/);
  assert.doesNotMatch(resultsSource, /energyProfile\.efficiency|energyProfile\.energyPrice/);
});
