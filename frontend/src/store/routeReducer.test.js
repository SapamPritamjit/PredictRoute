import assert from 'node:assert/strict';
import test from 'node:test';
import { getMockPois, getMockRoutes } from '../services/mockRouteService.js';
import { poiDiscoveryKey } from '../services/poiDiscovery.js';
import { canSubmitRoute } from '../services/predictRouteApi.js';
import { initialRouteState, routeReducer } from './routeReducer.js';

test('planner starts expanded with empty locations and no example routes', () => {
  assert.equal(initialRouteState.plannerExpanded, true);
  assert.equal(initialRouteState.origin, '');
  assert.equal(initialRouteState.destination, '');
  assert.equal(initialRouteState.originPlace, null);
  assert.equal(initialRouteState.destinationPlace, null);
  assert.deepEqual(initialRouteState.routes, []);
});

test('location edits clear stale selections and swapping preserves selected coordinates', () => {
  const origin = { name: 'New Delhi Station', latitude: 28.643, longitude: 77.219 };
  const destination = { name: 'India Gate', latitude: 28.6129, longitude: 77.2295 };
  const selectedOrigin = routeReducer(initialRouteState, {
    type: 'select-location',
    field: 'origin',
    place: origin,
  });
  const selectedBoth = routeReducer(selectedOrigin, {
    type: 'select-location',
    field: 'destination',
    place: destination,
  });
  const swapped = routeReducer(selectedBoth, { type: 'swap-locations' });
  const edited = routeReducer(swapped, {
    type: 'set-location',
    field: 'origin',
    value: 'Arbitrary typed text',
  });

  assert.equal(selectedBoth.originPlace, origin);
  assert.equal(selectedBoth.destinationPlace, destination);
  assert.equal(swapped.origin, 'India Gate');
  assert.equal(swapped.originPlace, destination);
  assert.equal(swapped.destination, 'New Delhi Station');
  assert.equal(swapped.destinationPlace, origin);
  assert.equal(edited.origin, 'Arbitrary typed text');
  assert.equal(edited.originPlace, null);
});

test('travel mode updates and selecting a POI category replaces the previous category', () => {
  const modeChanged = routeReducer(initialRouteState, {
    type: 'set-travel-mode',
    mode: 'bicycle',
  });
  const shopSelected = routeReducer(modeChanged, {
    type: 'toggle-nearby-category',
    category: 'shops',
  });
  const hospitalSelected = routeReducer(shopSelected, {
    type: 'toggle-nearby-category',
    category: 'hospitals',
  });
  const noCategory = routeReducer(hospitalSelected, {
    type: 'toggle-nearby-category',
    category: 'hospitals',
  });

  assert.equal(hospitalSelected.travelMode, 'bicycle');
  assert.deepEqual(hospitalSelected.nearbyCategories, ['hospitals']);
  assert.match(poiDiscoveryKey(hospitalSelected.nearbyCategories, {
    south: 28.5, west: 77.1, north: 28.8, east: 77.4, zoom: 11,
  }), /^hospitals\\|/);
  assert.deepEqual(noCategory.nearbyCategories, []);
});

test('vehicle selection defaults to car and survives collapsing and reopening the planner', () => {
  assert.equal(initialRouteState.travelMode, 'car');

  const selected = routeReducer(initialRouteState, {
    type: 'set-travel-mode',
    mode: 'walking',
  });
  const collapsed = routeReducer(selected, { type: 'show-routes', routes: getMockRoutes() });
  const reopened = routeReducer(collapsed, { type: 'edit-route' });

  assert.equal(collapsed.plannerExpanded, false);
  assert.equal(reopened.plannerExpanded, true);
  assert.equal(reopened.travelMode, 'walking');
});

test('legacy POI fixtures are explicitly marked as demo data', () => {
  const pois = getMockPois(['shops', 'hospitals', 'markets', 'parking']);

  assert.ok(pois.length > 0);
  assert.ok(pois.every((poi) => poi.source === 'demo'));
});

test('mock route alternatives contain no fabricated map geometry', () => {
  const routes = getMockRoutes();

  assert.ok(routes.length > 0);
  assert.ok(routes.every((route) => !('coordinates' in route) && !('positions' in route)));
});

test('selected autocomplete coordinates submit, while edited unselected text clears coordinates', () => {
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
  const withOrigin = routeReducer(initialRouteState, {
    type: 'select-location',
    field: 'origin',
    place: origin,
  });
  const withBothPlaces = routeReducer(withOrigin, {
    type: 'select-location',
    field: 'destination',
    place: destination,
  });
  const changedOrigin = routeReducer(withBothPlaces, {
    type: 'set-location',
    field: 'origin',
    value: 'Arbitrary unselected text',
  });

  assert.equal(canSubmitRoute(withBothPlaces.originPlace, withBothPlaces.destinationPlace), true);
  assert.equal(changedOrigin.originPlace, null);
  assert.equal(canSubmitRoute(changedOrigin.originPlace, changedOrigin.destinationPlace), false);
  assert.equal(withBothPlaces.destinationPlace.latitude, 28.6129);
  assert.equal(withBothPlaces.destinationPlace.longitude, 77.2295);
});

test('route eligibility requires valid selected coordinates for both locations', () => {
  const origin = { name: 'Connaught Place', latitude: 28.63, longitude: 77.22 };
  const destination = { name: 'India Gate', latitude: 28.6129, longitude: 77.2295 };

  assert.equal(canSubmitRoute(null, null), false);
  assert.equal(canSubmitRoute({ name: 'Typed place' }, destination), false);
  assert.equal(canSubmitRoute(origin, null), false);
  assert.equal(canSubmitRoute(origin, destination), true);
});

test('POI directions set the destination and expand a clean route planner', () => {
  const withRoutes = routeReducer(initialRouteState, {
    type: 'show-routes',
    routes: getMockRoutes(),
  });
  const place = {
    id: 'osm-node-123',
    name: 'Dr. Ram Manohar Lohia Hospital',
    category: 'hospitals',
    latitude: 28.6268,
    longitude: 77.2043,
    position: [28.6268, 77.2043],
    source: 'openstreetmap',
  };
  const directed = routeReducer(withRoutes, {
    type: 'set-destination-from-poi',
    place,
  });

  assert.equal(directed.destination, 'Dr. Ram Manohar Lohia Hospital');
  assert.equal(directed.destinationPlace, place);
  assert.equal(directed.plannerExpanded, true);
  assert.deepEqual(directed.routes, []);
  assert.equal(directed.selectedRouteId, null);

  const edited = routeReducer(directed, {
    type: 'set-location',
    field: 'destination',
    value: 'Typed destination',
  });
  assert.equal(edited.destinationPlace, null);
});

test('location edits and autocomplete selection invalidate routes and reject late results', () => {
  const routes = getMockRoutes();
  const requestStarted = routeReducer(initialRouteState, {
    type: 'begin-route-request',
    requestId: 41,
  });
  const found = routeReducer(requestStarted, {
    type: 'show-routes',
    routes,
    requestId: 41,
  });
  const edited = routeReducer(found, {
    type: 'set-location',
    field: 'origin',
    value: 'New origin',
  });

  assert.deepEqual(edited.routes, []);
  assert.equal(edited.selectedRouteId, null);
  assert.equal(edited.activeRouteRequestId, null);
  assert.equal(routeReducer(edited, {
    type: 'show-routes',
    routes,
    requestId: 41,
  }), edited);

  const pendingAgain = routeReducer(edited, {
    type: 'begin-route-request',
    requestId: 42,
  });
  const selected = routeReducer(pendingAgain, {
    type: 'select-location',
    field: 'destination',
    place: {
      name: 'New destination',
      latitude: 28.61,
      longitude: 77.23,
    },
  });
  assert.deepEqual(selected.routes, []);
  assert.equal(selected.destination, 'New destination');
  assert.equal(selected.activeRouteRequestId, null);
  assert.equal(routeReducer(selected, {
    type: 'show-routes',
    routes,
    requestId: 42,
  }), selected);
});

test('the newest route request wins when responses arrive out of order', () => {
  const routes = getMockRoutes();
  const firstStarted = routeReducer(initialRouteState, {
    type: 'begin-route-request',
    requestId: 101,
  });
  const secondStarted = routeReducer(firstStarted, {
    type: 'begin-route-request',
    requestId: 102,
  });
  const lateFirstResponse = routeReducer(secondStarted, {
    type: 'show-routes',
    routes,
    requestId: 101,
  });
  const currentResponse = routeReducer(lateFirstResponse, {
    type: 'show-routes',
    routes,
    requestId: 102,
  });

  assert.equal(lateFirstResponse, secondStarted);
  assert.deepEqual(currentResponse.routes, routes);
  assert.equal(currentResponse.selectedRouteId, routes[0].id);
  assert.equal(currentResponse.activeRouteRequestId, null);
});

test('Edit reopens the planner with locations but invalidates prior route results', () => {
  const origin = { name: 'Connaught Place', latitude: 28.63, longitude: 77.22 };
  const destination = { name: 'India Gate', latitude: 28.6129, longitude: 77.2295 };
  const selectedLocations = routeReducer(
    routeReducer(initialRouteState, { type: 'select-location', field: 'origin', place: origin }),
    { type: 'select-location', field: 'destination', place: destination },
  );
  const routes = getMockRoutes();
  const found = routeReducer(selectedLocations, {
    type: 'show-routes',
    routes,
    response: { route_options: [{ id: routes[0].id }] },
    resolvedPlaces: { origin: origin.name, destination: destination.name },
  });
  const selected = routeReducer(found, { type: 'select-route', routeId: 'tilak-marg' });
  const editing = routeReducer(selected, { type: 'edit-route' });

  assert.equal(found.plannerExpanded, false);
  assert.equal(selected.selectedRouteId, 'tilak-marg');
  assert.equal(editing.plannerExpanded, true);
  assert.equal(editing.origin, found.origin);
  assert.equal(editing.destination, found.destination);
  assert.equal(editing.originPlace, origin);
  assert.equal(editing.destinationPlace, destination);
  assert.deepEqual(editing.routes, []);
  assert.equal(editing.selectedRouteId, null);
  assert.equal(editing.routeResponse, null);
  assert.equal(editing.resolvedPlaces, null);
  assert.equal(editing.activeRouteRequestId, null);
});

test('energy profile stores only the selected energy type', () => {
  assert.deepEqual(initialRouteState.energyProfile, { energyType: 'petrol' });
  assert.equal(Object.hasOwn(initialRouteState.energyProfile, 'vehicleCategory'), false);
});

test('changing energy type selects backend defaults without storing manual values', () => {
  const diesel = routeReducer(initialRouteState, {
    type: 'set-energy-profile-field',
    field: 'energyType',
    value: 'diesel',
  });
  const electric = routeReducer(diesel, {
    type: 'set-energy-profile-field',
    field: 'energyType',
    value: 'electric',
  });

  assert.deepEqual(diesel.energyProfile, { energyType: 'diesel' });
  assert.deepEqual(electric.energyProfile, { energyType: 'electric' });
  assert.equal(routeReducer(electric, {
    type: 'set-energy-profile-field',
    field: 'efficiency',
    value: '12',
  }), electric);
});

test('changing travel mode derives the backend profile without adding a vehicle selector', () => {
  const motorcycle = routeReducer(initialRouteState, {
    type: 'set-travel-mode',
    mode: 'motorcycle',
  });
  const unsupported = routeReducer(motorcycle, {
    type: 'set-travel-mode',
    mode: 'bus',
  });

  assert.equal(motorcycle.travelMode, 'motorcycle');
  assert.equal(unsupported.travelMode, 'bus');
  assert.deepEqual(unsupported.energyProfile, { energyType: 'petrol' });
  assert.equal(Object.hasOwn(unsupported.energyProfile, 'vehicleCategory'), false);
});

test('travel-mode and energy-type edits preserve route alternatives and selection', () => {
  const routes = [
    { id: 'fastest', etaMinutes: 12, objective: 'predicted_travel_time', optimizationCost: 120 },
    { id: 'shortest', etaMinutes: 14, objective: 'distance', optimizationCost: 900 },
  ];
  const response = { route_options: [{ id: 'fastest' }, { id: 'shortest' }] };
  const found = routeReducer(initialRouteState, {
    type: 'show-routes',
    routes,
    response,
  });
  const selected = routeReducer(found, { type: 'select-route', routeId: 'shortest' });
  const modeChanged = routeReducer(selected, { type: 'set-travel-mode', mode: 'motorcycle' });
  const updated = routeReducer(modeChanged, {
    type: 'set-energy-profile-field',
    field: 'energyType',
    value: 'electric',
  });

  assert.equal(updated.routes, routes);
  assert.equal(updated.routeResponse, response);
  assert.equal(updated.selectedRouteId, 'shortest');
  assert.equal(updated.travelMode, 'motorcycle');
  assert.equal(updated.energyProfile.energyType, 'electric');
  assert.deepEqual(updated.routes.map(({ id, etaMinutes, objective, optimizationCost }) => ({
    id,
    etaMinutes,
    objective,
    optimizationCost,
  })), [
    { id: 'fastest', etaMinutes: 12, objective: 'predicted_travel_time', optimizationCost: 120 },
    { id: 'shortest', etaMinutes: 14, objective: 'distance', optimizationCost: 900 },
  ]);
});
