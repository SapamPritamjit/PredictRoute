import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  routeEndpointsFromResponse,
  routeGeometriesForRoutes,
  routeGeometriesFromResponse,
  routeOptionsFromResponse,
} from '../services/routeGeometry.js';
import { initialRouteState, routeReducer } from './routeReducer.js';

const routeResponse = {
  status: 'success',
  origin: {
    actual_latitude: 28.6315,
    actual_longitude: 77.2167,
  },
  destination: {
    actual_latitude: 28.6129,
    actual_longitude: 77.2295,
  },
  route_options: [
    {
      id: 'fastest',
      label: 'Fastest',
      objective: 'fastest',
      eta_minutes: 8,
      distance_km: 3.4,
      route_coordinates: [[28.6315, 77.2167], [28.62, 77.222], [28.6129, 77.2295]],
    },
    {
      id: 'shortest',
      label: 'Shortest',
      objective: 'shortest',
      eta_minutes: 9,
      distance_km: 3.1,
      route_coordinates: [[28.6315, 77.2167], [28.621, 77.225], [28.6129, 77.2295]],
    },
  ],
};

function routeWithResults() {
  const origin = {
    name: 'Connaught Place',
    display_name: 'Connaught Place, New Delhi',
    latitude: 28.6315,
    longitude: 77.2167,
  };
  const destination = {
    name: 'India Gate',
    display_name: 'India Gate, New Delhi',
    latitude: 28.6129,
    longitude: 77.2295,
  };
  const selectedLocations = routeReducer(
    routeReducer(initialRouteState, { type: 'select-location', field: 'origin', place: origin }),
    { type: 'select-location', field: 'destination', place: destination },
  );
  const pending = routeReducer(selectedLocations, {
    type: 'begin-route-request',
    requestId: 7,
  });
  const geometries = routeGeometriesFromResponse(routeResponse);

  return {
    geometries,
    state: routeReducer(pending, {
      type: 'show-routes',
      routes: routeOptionsFromResponse(routeResponse, geometries),
      response: routeResponse,
      resolvedPlaces: { origin: origin.display_name, destination: destination.display_name },
      requestId: 7,
    }),
  };
}

function assertMapHasNoRoute(state, oldGeometries) {
  assert.deepEqual(state.routes, []);
  assert.equal(state.selectedRouteId, null);
  assert.equal(state.routeResponse, null);
  assert.equal(state.resolvedPlaces, null);
  assert.equal(state.isLoadingRoute, false);
  assert.equal(state.routeError, '');
  assert.equal(state.activeRouteRequestId, null);
  assert.deepEqual(routeGeometriesFromResponse(state.routeResponse), []);
  assert.equal(routeEndpointsFromResponse(state.routeResponse), null);
  assert.deepEqual(routeGeometriesForRoutes(state.routes, oldGeometries), []);
}

test('editing either From or To after a successful route removes alternatives, ETA state, endpoints, and map lines', () => {
  const { state: found, geometries } = routeWithResults();

  assert.equal(found.routes.length, 2);
  assert.equal(found.selectedRouteId, 'fastest');
  assert.equal(found.routeResponse, routeResponse);
  assert.deepEqual(routeGeometriesForRoutes(found.routes, geometries), geometries);
  assert.ok(found.routes.every((route) => Number.isFinite(route.etaMinutes)));

  for (const field of ['origin', 'destination']) {
    const unchangedValue = routeReducer(found, {
      type: 'set-location',
      field,
      value: found[field],
    });
    assert.equal(unchangedValue, found, 'unchanged input values must not invalidate route results');

    const edited = routeReducer(found, {
      type: 'set-location',
      field,
      value: `${found[field]} edited`,
    });
    assert.equal(edited[`${field}Place`], null);
    assertMapHasNoRoute(edited, geometries);
  }
});

test('Edit keeps the selected locations and invalidates alternatives and map geometry', () => {
  const { state: found, geometries } = routeWithResults();
  const reopened = routeReducer(found, { type: 'edit-route' });

  assert.equal(reopened.plannerExpanded, true);
  assert.equal(reopened.origin, found.origin);
  assert.equal(reopened.destination, found.destination);
  assert.equal(reopened.originPlace, found.originPlace);
  assert.equal(reopened.destinationPlace, found.destinationPlace);
  assertMapHasNoRoute(reopened, geometries);
});

test('autocomplete selection, swapping, and POI Directions all use full route invalidation', () => {
  const { state: found, geometries } = routeWithResults();
  const suggestion = {
    name: 'Connaught Place Metro Station',
    latitude: 28.6328,
    longitude: 77.2197,
  };
  const poi = {
    name: 'Dr. Ram Manohar Lohia Hospital',
    latitude: 28.6268,
    longitude: 77.2043,
  };

  const cases = [
    routeReducer(found, { type: 'select-location', field: 'origin', place: suggestion }),
    routeReducer(found, { type: 'swap-locations' }),
    routeReducer(found, { type: 'set-destination-from-poi', place: poi }),
  ];

  for (const state of cases) assertMapHasNoRoute(state, geometries);
});

test('From and To text input handlers invalidate only actual value changes', () => {
  const plannerSource = readFileSync(
    new URL('../components/RoutePlanner/RoutePlanner.jsx', import.meta.url),
    'utf8',
  );
  const appSource = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
  const focusHandler = plannerSource.match(/onFocus=\{\(\) => \{([\s\S]*?)\}\}/)?.[1] ?? '';

  assert.match(plannerSource, /<LocationField\s+kind="origin"[\s\S]*?onChange=\{updateOrigin\}/);
  assert.match(plannerSource, /<LocationField\s+kind="destination"[\s\S]*?onChange=\{updateDestination\}/);
  assert.match(plannerSource, /onChange=\{\(event\) => \{\s*onChange\(event\.target\.value\)/);
  assert.doesNotMatch(focusHandler, /onChange|onSelect|clearRoutes|cancelPendingRoute/);
  assert.match(appSource, /if \(state\[field\] === value\) return;[\s\S]*?cancelPendingRoute\(\);[\s\S]*?actions\.setLocation\(field, value\)/);
});

test('an abort-insensitive stale response cannot restore a route or its map geometry after editing', () => {
  const { state: found, geometries } = routeWithResults();
  const pending = routeReducer(found, {
    type: 'begin-route-request',
    requestId: 8,
  });
  const edited = routeReducer(pending, {
    type: 'set-location',
    field: 'destination',
    value: 'India Gate East Gate',
  });
  const lateResponse = routeReducer(edited, {
    type: 'show-routes',
    requestId: 8,
    routes: found.routes,
    response: routeResponse,
    resolvedPlaces: found.resolvedPlaces,
  });

  assert.equal(lateResponse, edited);
  assertMapHasNoRoute(lateResponse, geometries);
});
