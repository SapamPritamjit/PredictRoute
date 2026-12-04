import assert from 'node:assert/strict';
import test from 'node:test';
import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';

const DEFAULT_PROFILES = {
  car: {
    petrol: { efficiency: 15, efficiencyUnit: 'km/L', price: 95, priceUnit: 'INR/L' },
    diesel: { efficiency: 18, efficiencyUnit: 'km/L', price: 88, priceUnit: 'INR/L' },
    electric: { efficiency: 15, efficiencyUnit: 'kWh/100km', price: 8, priceUnit: 'INR/kWh' },
  },
  motorcycle: {
    petrol: { efficiency: 40, efficiencyUnit: 'km/L', price: 95, priceUnit: 'INR/L' },
    electric: { efficiency: 4, efficiencyUnit: 'kWh/100km', price: 8, priceUnit: 'INR/kWh' },
  },
};

function energyEstimatesForDistance(distanceKm) {
  return Object.fromEntries(Object.entries(DEFAULT_PROFILES).map(([category, byEnergyType]) => [
    category,
    Object.fromEntries(Object.entries(byEnergyType).map(([energyType, profile]) => {
      const electric = energyType === 'electric';
      const consumption = electric
        ? distanceKm * profile.efficiency / 100
        : distanceKm / profile.efficiency;
      return [energyType, {
        vehicle_category: category,
        energy_type: energyType,
        efficiency: profile.efficiency,
        efficiency_unit: profile.efficiencyUnit,
        energy_price_inr: profile.price,
        price_unit: profile.priceUnit,
        currency: 'INR',
        reference_location: 'Delhi, India',
        estimate_basis: 'Configured approximate Delhi reference; prices are not live.',
        price_is_live: false,
        is_approximate: true,
        energy_consumption: consumption,
        energy_unit: electric ? 'kWh' : 'L',
        energy_cost_inr: consumption * profile.price,
        energy_distance_basis: 'graph_routed_distance_km',
      }];
    })),
  ]));
}

const ROUTE_RESPONSE = {
  status: 'success',
  origin: { actual_latitude: 28.6315, actual_longitude: 77.2167 },
  destination: { actual_latitude: 28.6129, actual_longitude: 77.2295 },
  request_time_seconds: 0.1,
  timing_snap_seconds: 0.01,
  timing_prediction_seconds: 0.02,
  timing_tomtom_seconds: 0.03,
  timing_weight_seconds: 0.01,
  timing_route_generation_seconds: 0.01,
  route_options: [
    {
      id: 'fastest',
      label: 'Fastest',
      objective: 'fastest',
      eta_minutes: 8,
      distance_km: 3,
      graph_routed_distance_km: 3,
      total_displayed_distance_km: 3.4,
      energy_estimates: energyEstimatesForDistance(3),
      route_coordinates: [[28.6315, 77.2167], [28.632, 77.217], [28.62, 77.222], [28.612, 77.229], [28.6129, 77.2295]],
      geometry_connectors: [
        { endpoint: 'origin', road_routed: false, from_coordinate: [28.6315, 77.2167], to_coordinate: [28.632, 77.217] },
        { endpoint: 'destination', road_routed: false, from_coordinate: [28.612, 77.229], to_coordinate: [28.6129, 77.2295] },
      ],
    },
    {
      id: 'shortest',
      label: 'Shortest',
      objective: 'shortest',
      eta_minutes: 9,
      distance_km: 2.5,
      graph_routed_distance_km: 2.5,
      total_displayed_distance_km: 3.1,
      energy_estimates: energyEstimatesForDistance(2.5),
      route_coordinates: [[28.6315, 77.2167], [28.632, 77.217], [28.621, 77.225], [28.612, 77.229], [28.6129, 77.2295]],
      geometry_connectors: [
        { endpoint: 'origin', road_routed: false, from_coordinate: [28.6315, 77.2167], to_coordinate: [28.632, 77.217] },
        { endpoint: 'destination', road_routed: false, from_coordinate: [28.612, 77.229], to_coordinate: [28.6129, 77.2295] },
      ],
    },
  ],
};

const mockModuleIds = {
  map: '\0predictroute-test-map',
  nearby: '\0predictroute-test-nearby',
  autocomplete: '\0predictroute-test-autocomplete',
};

function appIntegrationMocks() {
  return {
    name: 'predictroute-app-interaction-test-mocks',
    enforce: 'pre',
    resolveId(source) {
      const normalized = source.replaceAll('\\', '/');
      if (normalized.endsWith('components/MapView/MapView.jsx')) return mockModuleIds.map;
      if (normalized.endsWith('hooks/useNearbyPois.js')) return mockModuleIds.nearby;
      if (normalized.endsWith('hooks/usePlaceAutocomplete.js')) return mockModuleIds.autocomplete;
      return null;
    },
    load(id) {
      if (id === mockModuleIds.map) {
        return `
          import React from 'react';
          import { routeGeometriesForRoutes } from '/services/routeGeometry.js';
          export default function MapView({ routes, routeGeometries, routeEndpoints }) {
            const lines = routeGeometriesForRoutes(routes, routeGeometries);
            const endpointMarkers = routeEndpoints
              ? ['origin', 'destination'].filter((endpoint) => Array.isArray(routeEndpoints[endpoint]))
              : [];
            const connectors = lines.flatMap((geometry) => (geometry.connectors ?? []).map((connector) => (
              React.createElement('svg', {
                key: geometry.id + '-' + connector.endpoint,
                'data-testid': 'route-connector',
                'data-route-id': geometry.id,
                'data-endpoint': connector.endpoint,
              })
            )));
            return React.createElement('div', { 'data-testid': 'map' },
              ...lines.map((geometry) => React.createElement('svg', {
                key: geometry.id,
                'data-testid': 'route-line',
                'data-route-id': geometry.id,
                'data-vertex-count': geometry.positions.length,
              })),
              ...connectors,
              ...endpointMarkers.map((endpoint) => React.createElement('span', {
                key: endpoint,
                'data-testid': 'route-endpoint-marker',
                'data-endpoint': endpoint,
              })));
          }
        `;
      }
      if (id === mockModuleIds.nearby) {
        return `
          export function useNearbyPois() {
            return {
              places: [], loading: false, error: '', freshness: '',
              broadZoom: false, retry() {},
            };
          }
          export function useNearbyRoutePois(categories, routeCoordinates) {
            if (typeof window !== 'undefined') {
              window.__routePoiSearches ??= [];
              window.__routePoiSearches.push({ categories, routeCoordinates });
            }
            return { places: [], loading: false, error: '', freshness: '', retry() {} };
          }
        `;
      }
      if (id === mockModuleIds.autocomplete) {
        return `
          export function usePlaceAutocomplete(query) {
            return {
              state: { query, suggestions: [], loading: false, searched: false, error: '' },
              dismissSuggestions() {},
            };
          }
        `;
      }

      return null;
    },
  };
}

function installDom(dom) {
  const names = [
    'window', 'document', 'navigator', 'HTMLElement', 'HTMLInputElement',
    'Node', 'Event', 'MouseEvent', 'getComputedStyle', 'IS_REACT_ACT_ENVIRONMENT',
  ];
  const saved = new Map(names.map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]));
  const values = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement,
    HTMLInputElement: dom.window.HTMLInputElement,
    Node: dom.window.Node,
    Event: dom.window.Event,
    MouseEvent: dom.window.MouseEvent,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  for (const [name, value] of Object.entries(values)) {
    Object.defineProperty(globalThis, name, {
      configurable: true,
      writable: true,
      value,
    });
  }
  return () => {
    for (const [name, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  };
}

function responseForRoute(requestNumber = 1) {
  const response = structuredClone(ROUTE_RESPONSE);
  if (requestNumber > 1) {
    response.route_options[0].eta_minutes += 10 * (requestNumber - 1);
  }
  return {
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    text: async () => JSON.stringify(response),
  };
}

async function dispatchClick(element, dom) {
  await act(async () => {
    element.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
  });
}

async function choosePopularPlace(container, dom, label, name) {
  const input = container.querySelector(`[aria-label="${label}"]`);
  await act(async () => input.focus());
  const option = [...container.querySelectorAll('[role="option"]')]
    .find((candidate) => candidate.textContent.includes(name));
  assert.ok(option, `expected ${name} in ${label} autocomplete suggestions`);
  await dispatchClick(option, dom);
}

async function waitFor(predicate, description) {
  for (let attempt = 0; attempt < 40; attempt += 1) {
    if (predicate()) return;
    await act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
  }
  assert.fail(`timed out waiting for ${description}`);
}

async function setInputValue(input, value, dom) {
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(
      dom.window.HTMLInputElement.prototype,
      'value',
    ).set;
    setter.call(input, value);
    input.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  });
}

async function setSelectValue(select, value, dom) {
  await act(async () => {
    select.value = value;
    select.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
  });
}

async function startViteApp() {
  const configFile = fileURLToPath(new URL('../../vite.config.js', import.meta.url));
  const server = await createServer({
    configFile,
    plugins: [appIntegrationMocks()],
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false },
    appType: 'custom',
    logLevel: 'error',
  });
  const { default: App } = await server.ssrLoadModule('/App.jsx');
  return { server, App };
}

test('Edit hides stale results without a request and Find Route displays fresh alternatives', async () => {
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: 'http://localhost/',
  });
  const restoreDom = installDom(dom);
  const previousFetch = globalThis.fetch;
  const previousInfo = console.info;
  const previousDebug = console.debug;
  console.info = () => {};
  console.debug = () => {};
  let requestedRoutePayload;
  let routeRequestCount = 0;
  globalThis.fetch = async (_url, options) => {
    routeRequestCount += 1;
    requestedRoutePayload = JSON.parse(options.body);
    return responseForRoute(routeRequestCount);
  };

  let server;
  let root;
  try {
    const clientModule = await import('react-dom/client');
    const app = await startViteApp();
    server = app.server;
    const { App } = app;
    const container = dom.window.document.getElementById('root');

    for (const [label, newValue] of [
      ['Origin', 'Connaught Place, edited'],
      ['Destination', 'India Gate, edited'],
    ]) {
      routeRequestCount = 0;
      requestedRoutePayload = undefined;
      root = clientModule.createRoot(container);
      await act(async () => root.render(React.createElement(App)));
      await choosePopularPlace(container, dom, 'Origin', 'Connaught Place');
      await choosePopularPlace(container, dom, 'Destination', 'India Gate');
      const profileSection = container.querySelector('.energy-profile-section--planner');
      const findRouteButton = container.querySelector('.find-route-button');
      assert.ok(profileSection, 'energy type appears in the initial route planner');
      assert.match(profileSection.textContent, /Energy type/);
      assert.equal(findRouteButton.disabled, false);
      assert.ok(
        profileSection.compareDocumentPosition(findRouteButton)
          & dom.window.Node.DOCUMENT_POSITION_FOLLOWING,
        'energy type appears before Find Route',
      );
      assert.equal(container.querySelector('[aria-label="Vehicle category"]'), null);
      assert.equal(container.querySelector('[aria-label="Efficiency (km/L)"]'), null);
      assert.equal(container.querySelector('[aria-label="Energy price (₹/L)"]'), null);
      await act(async () => {
        container.querySelector('form').dispatchEvent(
          new dom.window.Event('submit', { bubbles: true, cancelable: true }),
        );
      });
      await waitFor(
        () => container.querySelectorAll('.route-option').length === 2,
        'route alternatives to render',
      );
      assert.equal(routeRequestCount, 1);
      assert.equal(requestedRoutePayload.travel_mode, 'car');
      assert.equal(requestedRoutePayload.energy_type, 'petrol');
      assert.equal(Object.hasOwn(requestedRoutePayload, 'vehicle'), false);
      assert.equal(Object.hasOwn(requestedRoutePayload, 'efficiency'), false);
      assert.equal(Object.hasOwn(requestedRoutePayload, 'energy_price'), false);
      assert.equal(container.querySelectorAll('[data-testid="route-line"]').length, 2);
      assert.equal(container.querySelectorAll('[data-testid="route-connector"]').length, 4);
      assert.equal(container.querySelectorAll('[data-testid="route-endpoint-marker"]').length, 2);
      assert.equal(container.querySelectorAll('.route-eta').length, 2);

      const routeRoadPaths = {
        fastest: [[28.632, 77.217], [28.62, 77.222], [28.612, 77.229]],
        shortest: [[28.632, 77.217], [28.621, 77.225], [28.612, 77.229]],
      };
      const routeSearch = () => dom.window.__routePoiSearches.at(-1);
      await waitFor(
        () => JSON.stringify(routeSearch()?.routeCoordinates) === JSON.stringify(routeRoadPaths.fastest),
        'selected route corridor geometry',
      );
      await dispatchClick(container.querySelectorAll('.route-option')[1], dom);
      await waitFor(
        () => JSON.stringify(routeSearch()?.routeCoordinates) === JSON.stringify(routeRoadPaths.shortest),
        'alternate route corridor geometry',
      );

      await dispatchClick(container.querySelector('.edit-route-button'), dom);
      const input = container.querySelector(`[aria-label="${label}"]`);
      assert.ok(input, `${label} input remains available after Edit`);
      assert.equal(routeRequestCount, 1, 'opening Edit does not request another route');
      assert.equal(container.querySelectorAll('[data-testid="route-line"]').length, 0);
      assert.equal(container.querySelectorAll('[data-testid="route-connector"]').length, 0);
      assert.equal(container.querySelectorAll('[data-testid="route-endpoint-marker"]').length, 0);
      assert.equal(container.querySelectorAll('.route-option').length, 0);
      assert.equal(container.querySelectorAll('.route-eta').length, 0);
      assert.equal(container.querySelector('.route-results'), null);
      assert.equal(input.value, label === 'Origin' ? 'Connaught Place, New Delhi' : 'India Gate, New Delhi');
      await act(async () => input.focus());
      assert.equal(input.value, label === 'Origin' ? 'Connaught Place, New Delhi' : 'India Gate, New Delhi');

      await act(async () => {
        container.querySelector('form').dispatchEvent(
          new dom.window.Event('submit', { bubbles: true, cancelable: true }),
        );
      });
      await waitFor(
        () => routeRequestCount === 2 && container.querySelectorAll('.route-option').length === 2,
        'fresh route alternatives after Find Route',
      );
      assert.match(container.querySelector('.route-option .route-eta').textContent, /18/);
      assert.equal(container.querySelectorAll('[data-testid="route-line"]').length, 2);
      assert.equal(container.querySelectorAll('.route-eta').length, 2);

      await dispatchClick(container.querySelector('.edit-route-button'), dom);
      const editedInput = container.querySelector(`[aria-label="${label}"]`);
      await setInputValue(editedInput, newValue, dom);
      assert.equal(editedInput.value, newValue);
      assert.equal(routeRequestCount, 2, 'changing a location does not reuse or re-request an old result');
      assert.equal(container.querySelectorAll('[data-testid="route-line"]').length, 0);
      assert.equal(container.querySelectorAll('[data-testid="route-endpoint-marker"]').length, 0);
      assert.equal(container.querySelectorAll('.route-option').length, 0);
      assert.equal(container.querySelectorAll('.route-eta').length, 0);
      assert.equal(container.querySelector('.route-results'), null);
      await act(async () => root.unmount());
      root = null;
    }
  } finally {
    if (root) await act(async () => root.unmount());
    if (server) await server.close();
    globalThis.fetch = previousFetch;
    console.info = previousInfo;
    console.debug = previousDebug;
    restoreDom();
    dom.window.close();
  }
});

test('profile changes reuse backend estimates without regenerating route alternatives', async () => {
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: 'http://localhost/',
  });
  const restoreDom = installDom(dom);
  const previousFetch = globalThis.fetch;
  const previousInfo = console.info;
  const previousDebug = console.debug;
  console.info = () => {};
  console.debug = () => {};
  let routeRequestCount = 0;
  let requestedRoutePayload;
  globalThis.fetch = async (_url, options) => {
    routeRequestCount += 1;
    requestedRoutePayload = JSON.parse(options.body);
    return responseForRoute(routeRequestCount);
  };

  let server;
  let root;
  try {
    const clientModule = await import('react-dom/client');
    const app = await startViteApp();
    server = app.server;
    const { App } = app;
    const container = dom.window.document.getElementById('root');
    root = clientModule.createRoot(container);
    await act(async () => root.render(React.createElement(App)));
    await choosePopularPlace(container, dom, 'Origin', 'Connaught Place');
    await choosePopularPlace(container, dom, 'Destination', 'India Gate');
    await act(async () => {
      container.querySelector('form').dispatchEvent(
        new dom.window.Event('submit', { bubbles: true, cancelable: true }),
      );
    });
    await waitFor(() => container.querySelectorAll('.route-option').length === 2, 'route alternatives');

    const cards = () => [...container.querySelectorAll('.route-option')];
    const originalRouteOrder = cards().map((card) => card.querySelector('.route-name').textContent);
    const originalEtas = cards().map((card) => card.querySelector('.route-eta').textContent);
    assert.equal(routeRequestCount, 1);
    assert.equal(requestedRoutePayload.travel_mode, 'car');
    assert.equal(requestedRoutePayload.energy_type, 'petrol');
    assert.equal(Object.hasOwn(requestedRoutePayload, 'vehicle'), false);
    assert.equal(container.querySelector('[aria-label="Efficiency (km/L)"], [aria-label="Energy price (₹/L)"]'), null);
    assert.match(cards()[0].textContent, /Vehicle profile: Car · Petrol/);
    assert.match(cards()[0].textContent, /Efficiency assumption: 15 km\/L/);
    assert.match(cards()[0].textContent, /Energy price assumption: ₹95\.00\/L · Delhi, India/);
    assert.match(cards()[0].textContent, /Approx\. 0\.2 L/);

    await dispatchClick(cards()[1], dom);
    assert.equal(cards()[1].getAttribute('aria-pressed'), 'true');
    const resultEnergyType = container.querySelector('[aria-label="Results energy type"]');
    await setSelectValue(resultEnergyType, 'electric', dom);
    assert.match(cards()[0].textContent, /Vehicle profile: Car · Electric/);
    assert.match(cards()[0].textContent, /Approx\. 0\.45 kWh/);
    assert.match(cards()[0].textContent, /₹3\.60 estimated cost/);
    assert.equal(cards()[1].getAttribute('aria-pressed'), 'true');
    assert.equal(routeRequestCount, 1, 'changing energy type must not rerun routing');

    const resultTravelMode = container.querySelector('[aria-label="Results travel mode"]');
    await setSelectValue(resultTravelMode, 'motorcycle', dom);
    assert.match(cards()[0].textContent, /Vehicle profile: Motorcycle · Electric/);
    assert.match(cards()[0].textContent, /Efficiency assumption: 4 kWh\/100km/);
    assert.match(cards()[0].textContent, /Approx\. 0\.12 kWh/);
    assert.equal(routeRequestCount, 1, 'changing travel mode must not rerun routing');
    assert.equal(container.querySelectorAll('[data-testid="route-line"]').length, 2);
    assert.equal(container.querySelectorAll('.route-option').length, 2);
    assert.deepEqual(cards().map((card) => card.querySelector('.route-name').textContent), originalRouteOrder);
    assert.deepEqual(cards().map((card) => card.querySelector('.route-eta').textContent), originalEtas);

    await setSelectValue(resultTravelMode, 'bus', dom);
    assert.ok(cards().every((card) => card.textContent.includes('Energy estimates are unavailable')));
    assert.ok(cards().every((card) => !/Approx\. [\d.]+/.test(card.textContent)));
    assert.equal(routeRequestCount, 1);
    assert.equal(cards()[1].getAttribute('aria-pressed'), 'true');
  } finally {
    if (root) await act(async () => root.unmount());
    if (server) await server.close();
    globalThis.fetch = previousFetch;
    console.info = previousInfo;
    console.debug = previousDebug;
    restoreDom();
    dom.window.close();
  }
});

test('a fetch that ignores abort cannot restore stale results or map geometry after an edit', async () => {
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: 'http://localhost/',
  });
  const restoreDom = installDom(dom);
  const previousFetch = globalThis.fetch;
  const previousInfo = console.info;
  const previousDebug = console.debug;
  console.info = () => {};
  console.debug = () => {};
  let resolveFetch;
  globalThis.fetch = () => new Promise((resolve) => {
    resolveFetch = () => resolve(responseForRoute());
  });

  let server;
  let root;
  try {
    const clientModule = await import('react-dom/client');
    const app = await startViteApp();
    server = app.server;
    const { App } = app;
    root = clientModule.createRoot(dom.window.document.getElementById('root'));
    const container = dom.window.document.getElementById('root');
    await act(async () => root.render(React.createElement(App)));
    await choosePopularPlace(container, dom, 'Origin', 'Connaught Place');
    await choosePopularPlace(container, dom, 'Destination', 'India Gate');
    await act(async () => {
      container.querySelector('form').dispatchEvent(
        new dom.window.Event('submit', { bubbles: true, cancelable: true }),
      );
    });
    await waitFor(() => typeof resolveFetch === 'function', 'route request to start');

    await setInputValue(
      container.querySelector('[aria-label="Destination"]'),
      'India Gate East Gate',
      dom,
    );
    assert.equal(container.querySelectorAll('[data-testid="route-line"]').length, 0);
    assert.equal(container.querySelectorAll('[data-testid="route-endpoint-marker"]').length, 0);
    assert.equal(container.querySelectorAll('.route-option').length, 0);

    await act(async () => resolveFetch());
    await waitFor(() => container.querySelector('[aria-label="Destination"]')?.value === 'India Gate East Gate', 'the edited destination to remain');
    assert.equal(container.querySelectorAll('[data-testid="route-line"]').length, 0);
    assert.equal(container.querySelectorAll('[data-testid="route-endpoint-marker"]').length, 0);
    assert.equal(container.querySelectorAll('.route-option').length, 0);
  } finally {
    if (resolveFetch) resolveFetch();
    if (root) await act(async () => root.unmount());
    if (server) await server.close();
    globalThis.fetch = previousFetch;
    console.info = previousInfo;
    console.debug = previousDebug;
    restoreDom();
    dom.window.close();
  }
});
