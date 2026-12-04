import assert from 'node:assert/strict';
import test from 'node:test';
import {
  isBroadPoiZoom,
  poiDiscoveryEligibility,
  poiCellPlanForBounds,
  poiViewportPlanForBounds,
  poiDiscoveryKey,
  poiDisplayLimitForZoom,
  poiRequestKey,
  poiRouteRequestKey,
  normalizePoiRouteCoordinates,
  selectPoisForDisplay,
} from './poiDiscovery.js';
import {
  POI_PROVIDER_FAILURE_MESSAGE,
  poiProviderErrorMessage,
} from '../hooks/useNearbyPois.js';

function poi(id, latitude, longitude, category = 'shops') {
  return {
    id,
    name: `Mapped place ${id}`,
    category,
    latitude,
    longitude,
    position: [latitude, longitude],
    source: 'openstreetmap',
  };
}

function gridPois(rows = 20, columns = 20) {
  return Array.from({ length: rows * columns }, (_, index) => {
    const row = Math.floor(index / columns);
    const column = index % columns;
    return poi(
      `poi-${String(row).padStart(2, '0')}-${String(column).padStart(2, '0')}`,
      28 + (row + 0.5) / rows,
      77 + (column + 0.5) / columns,
    );
  });
}

const broadBounds = { south: 28, west: 77, north: 29, east: 78, zoom: 8 };

test('enables POI discovery only at neighborhood zoom and applies render limits', () => {
  assert.equal(poiDisplayLimitForZoom(12.99), 0);
  assert.equal(poiDisplayLimitForZoom(13), 150);
  assert.equal(poiDisplayLimitForZoom(13.99), 150);
  assert.equal(poiDisplayLimitForZoom(14), 500);
  assert.equal(isBroadPoiZoom(12.99), true);
  assert.equal(isBroadPoiZoom(13), false);
});

test('reports the zoom threshold separately from viewport resource-budget eligibility', () => {
  const belowThreshold = poiDiscoveryEligibility(['shops'], { ...broadBounds, zoom: 12.99 });
  const atThreshold = poiDiscoveryEligibility(['shops'], {
    south: 28.61,
    west: 77.19,
    north: 28.63,
    east: 77.22,
    zoom: 13,
  });

  assert.equal(belowThreshold.zoomThreshold, 13);
  assert.equal(belowThreshold.eligible, false);
  assert.equal(belowThreshold.reason, 'below-zoom-threshold');
  assert.equal(atThreshold.zoom, 13);
  assert.equal(atThreshold.eligible, true);
  assert.ok(atThreshold.plannedCells > 0);
});

test('splits neighborhood viewports into bounded, zoom-scaled reusable cells', () => {
  const viewport = { south: 28.61, west: 77.19, north: 28.63, east: 77.22, zoom: 13 };
  const plan = poiCellPlanForBounds(viewport);
  const repeatedPlan = poiCellPlanForBounds(viewport);
  const movedWithinCells = poiCellPlanForBounds({ ...viewport, south: 28.6104, east: 77.2204 });
  const detailedPlan = poiCellPlanForBounds({ ...viewport, zoom: 14 });
  const cappedPlan = poiCellPlanForBounds({
    south: 28.2,
    west: 76.5,
    north: 29,
    east: 77.8,
    zoom: 13,
  });

  assert.equal(plan.tooMany, false);
  assert.ok(plan.cells.length > 0);
  assert.deepEqual(repeatedPlan.cells.map(({ key }) => key), plan.cells.map(({ key }) => key));
  assert.notDeepEqual(movedWithinCells.cells.map(({ key }) => key), plan.cells.map(({ key }) => key));
  assert.ok(plan.cells.every(({ bounds: cell }) => (
    cell.south >= viewport.south
      && cell.west >= viewport.west
      && cell.north <= viewport.north
      && cell.east <= viewport.east
  )));
  assert.ok(detailedPlan.cells.length >= plan.cells.length);
  assert.equal(cappedPlan.tooMany, true);
});

test('does not render broad-area cached POIs before neighborhood zoom', () => {
  assert.deepEqual(selectPoisForDisplay(gridPois(), {
    bounds: broadBounds,
    categories: ['shops'],
  }), []);
});

test('applies neighborhood and detailed render limits after zoom changes', () => {
  const places = gridPois(25, 24);
  const medium = selectPoisForDisplay(places, {
    bounds: { ...broadBounds, zoom: 13 },
    categories: ['shops'],
  });
  const detailed = selectPoisForDisplay(places, {
    bounds: { ...broadBounds, zoom: 14 },
    categories: ['shops'],
  });
  const broad = selectPoisForDisplay(places, {
    bounds: broadBounds,
    categories: ['shops'],
  });

  assert.equal(broad.length, 0);
  assert.equal(medium.length, 150);
  assert.equal(detailed.length, 500);
});

test('deduplicates POI IDs and applies category changes before sampling', () => {
  const places = [
    poi('shared-id', 28.2, 77.2, 'shops'),
    poi('shared-id', 28.8, 77.8, 'shops'),
    poi('hospital-id', 28.6, 77.6, 'hospitals'),
    ...gridPois(6, 6),
  ];

  const shops = selectPoisForDisplay(places, {
    bounds: { ...broadBounds, zoom: 13 },
    categories: ['shops'],
  });
  const hospitals = selectPoisForDisplay(places, {
    bounds: { ...broadBounds, zoom: 13 },
    categories: ['hospitals'],
  });

  assert.equal(new Set(shops.map(({ id }) => id)).size, shops.length);
  assert.equal(shops.filter(({ id }) => id === 'shared-id').length, 1);
  assert.ok(shops.every(({ category }) => category === 'shops'));
  assert.deepEqual(hospitals.map(({ id }) => id), ['hospital-id']);
});

test('prefers common shop types only when backed by real OSM tag values', () => {
  const denselyLocatedShops = Array.from({ length: 500 }, (_, index) => poi(
    `a-shop-${String(index).padStart(3, '0')}`,
    28.25 + index * 0.000001,
    77.25 + index * 0.000001,
  ));
  const supermarket = {
    ...poi('z-supermarket', 28.2535, 77.2535),
    osmValue: 'supermarket',
  };
  const selected = selectPoisForDisplay([...denselyLocatedShops, supermarket], {
    bounds: { ...broadBounds, zoom: 14 },
    categories: ['shops'],
  });

  assert.equal(selected.length, 500);
  assert.equal(selected[0].id, 'z-supermarket');
  assert.ok(selected.some(({ id }) => id === 'z-supermarket'));
});

test('route corridor query identity includes the selected path, categories, and buffer', () => {
  const route = [[28.61, 77.2], [28.62, 77.21], [28.63, 77.22]];
  const alternate = [[28.61, 77.2], [28.625, 77.215], [28.63, 77.22]];
  const key = poiRouteRequestKey(['shops', 'hospitals'], route, 500);

  assert.notEqual(key, poiRouteRequestKey(['shops', 'hospitals'], alternate, 500));
  assert.notEqual(key, poiRouteRequestKey(['shops', 'hospitals'], route, 750));
  assert.equal(key, poiRouteRequestKey(['hospitals', 'shops'], route, 500));
  assert.deepEqual(normalizePoiRouteCoordinates(route), route);
  assert.equal(normalizePoiRouteCoordinates([[28.61, 77.2]]), null);
  assert.equal(normalizePoiRouteCoordinates([[28.61, 181], [28.62, 77.21]]), null);
  assert.equal(poiRouteRequestKey(['shops'], route, 0), '');
});

test('uses one bounded visible query and reuses identical query bounds across zoom changes', () => {
  const categories = ['shops', 'hospitals'];
  const viewport = { south: 28.61, west: 77.19, north: 28.63, east: 77.22, zoom: 13 };
  const slightlyMoved = { ...viewport, south: viewport.south + 0.0004 };
  const zoomed = { ...viewport, zoom: 14 };

  assert.notEqual(poiRequestKey(categories, viewport), poiRequestKey([...categories].reverse(), slightlyMoved));
  assert.equal(poiRequestKey(categories, viewport), poiRequestKey(categories, zoomed));
  assert.notEqual(poiDiscoveryKey(categories, viewport), poiDiscoveryKey(categories, zoomed));
});

test('plans one request for normal viewports and two visible rectangles across the antimeridian', () => {
  const viewport = { south: 28.61, west: 77.19, north: 28.63, east: 77.22, zoom: 13 };
  const ordinaryPlan = poiViewportPlanForBounds(viewport);
  const crossingPlan = poiViewportPlanForBounds({
    south: 10,
    west: 179.99,
    north: 10.01,
    east: -179.99,
    zoom: 13,
  });

  assert.equal(ordinaryPlan.count, 1);
  assert.deepEqual(ordinaryPlan.cells[0].bounds, viewport);
  assert.equal(crossingPlan.count, 2);
  assert.deepEqual(crossingPlan.cells.map(({ bounds: cell }) => [cell.west, cell.east]), [
    [179.99, 180],
    [-180, -179.99],
  ]);
  assert.ok(crossingPlan.cells.every(({ bounds: cell }) => (
    cell.south >= 10 && cell.north <= 10.01
  )));
});

test('uses the requested temporary-provider failure feedback', () => {
  assert.equal(
    POI_PROVIDER_FAILURE_MESSAGE,
    'Nearby places are temporarily unavailable. Geoapify Places is busy. Please try again shortly.',
  );
});

test('surfaces timeout and rate-limit provider errors instead of treating them as empty results', () => {
  assert.equal(
    poiProviderErrorMessage({ code: 'TIMEOUT' }),
    'Geoapify Places discovery timed out. Please try again shortly.',
  );
  assert.equal(
    poiProviderErrorMessage({
      cause: { status: 429, message: 'Geoapify Places rate limit reached (HTTP 429).' },
    }),
    'Geoapify Places rate limit reached (HTTP 429).',
  );
  assert.equal(
    poiProviderErrorMessage({ cause: { providerFailure: true, message: 'Geoapify Places authentication failed (HTTP 401).' } }),
    'Geoapify Places authentication failed (HTTP 401).',
  );
});

test('returns no markers for an empty cache or no selected category', () => {
  const places = gridPois();
  assert.deepEqual(selectPoisForDisplay([], { bounds: broadBounds, categories: ['shops'] }), []);
  assert.deepEqual(selectPoisForDisplay(places, { bounds: broadBounds, categories: [] }), []);
});
