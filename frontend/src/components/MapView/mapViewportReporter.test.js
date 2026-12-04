import assert from 'node:assert/strict';
import test from 'node:test';
import { executePoiDiscoveryRequest } from '../../hooks/useNearbyPois.js';
import {
  poiDiscoveryEligibility,
  POI_ZOOM_IN_MESSAGE,
} from '../../services/poiDiscovery.js';
import { createPoiDiscoveryService } from '../../services/poiService.js';
import { subscribeToMapViewport } from './mapViewportReporter.js';

function viewport(zoom = 13, offset = 0) {
  return {
    south: 28.601 + offset,
    west: 77.201 + offset,
    north: 28.61 + offset,
    east: 77.21 + offset,
    zoom,
  };
}

function place(id, category = 'shops') {
  return {
    id,
    name: `Place ${id}`,
    category,
    latitude: 28.605,
    longitude: 77.205,
    position: [28.605, 77.205],
  };
}

class FakeMap {
  constructor(initialViewport, { ready = true } = {}) {
    this.viewport = initialViewport;
    this.ready = ready;
    this.handlers = new Map();
    this.boundsReads = 0;
    this.zoomReads = 0;
  }

  on(event, handler) {
    const handlers = this.handlers.get(event) ?? new Set();
    handlers.add(handler);
    this.handlers.set(event, handlers);
    return this;
  }

  off(event, handler) {
    this.handlers.get(event)?.delete(handler);
    return this;
  }

  whenReady(handler) {
    if (this.ready) handler.call(this);
    else this.on('load', handler);
    return this;
  }

  getBounds() {
    this.boundsReads += 1;
    return {
      getSouth: () => this.viewport.south,
      getWest: () => this.viewport.west,
      getNorth: () => this.viewport.north,
      getEast: () => this.viewport.east,
    };
  }

  getZoom() {
    this.zoomReads += 1;
    return this.viewport.zoom;
  }

  fire(event) {
    for (const handler of this.handlers.get(event) ?? []) handler.call(this);
    return this;
  }

  becomeReady() {
    this.ready = true;
    this.fire('load');
  }
}

function createService(providerCalls) {
  return createPoiDiscoveryService({
    discover: async (request) => {
      providerCalls.push(request);
      return [place(`initial-${request.categories[0]}`, request.categories[0])];
    },
  });
}

test('publishes the initial viewport only when Leaflet becomes ready', () => {
  const map = new FakeMap(viewport(13), { ready: false });
  const reported = [];
  subscribeToMapViewport(map, (value) => reported.push(value));

  assert.deepEqual(reported, []);
  assert.equal(map.boundsReads, 0);
  assert.equal(map.zoomReads, 0);
  map.becomeReady();

  assert.deepEqual(reported, [viewport(13)]);
  assert.equal(map.boundsReads, 1);
  assert.equal(map.zoomReads, 1);
});

test('initial load at zoom 11 publishes zoom guidance and does not call Geoapify', async () => {
  const map = new FakeMap(viewport(11));
  const providerCalls = [];
  const service = createService(providerCalls);
  let initialViewport;
  subscribeToMapViewport(map, (value) => { initialViewport = value; });

  const eligibility = poiDiscoveryEligibility(['shops'], initialViewport);
  const outcome = await executePoiDiscoveryRequest({
    service,
    bounds: initialViewport,
    categories: ['shops'],
  });

  assert.equal(initialViewport.zoom, 11);
  assert.equal(eligibility.reason, 'below-zoom-threshold');
  assert.equal(eligibility.eligible, false);
  assert.equal(POI_ZOOM_IN_MESSAGE, 'Zoom in to search for nearby places in the visible map area.');
  assert.equal(outcome, 'ineligible');
  assert.equal(providerCalls.length, 0);
});

test('initial load at zoom 13 is eligible and automatically discovers the selected category', async () => {
  const map = new FakeMap(viewport(13));
  const providerCalls = [];
  const service = createService(providerCalls);
  let initialViewport;
  subscribeToMapViewport(map, (value) => { initialViewport = value; });

  const outcome = await executePoiDiscoveryRequest({
    service,
    bounds: initialViewport,
    categories: ['hospitals'],
  });

  assert.equal(initialViewport.zoom, 13);
  assert.equal(poiDiscoveryEligibility(['hospitals'], initialViewport).eligible, true);
  assert.equal(outcome, 'success');
  assert.equal(providerCalls.length, 1);
  assert.deepEqual(providerCalls[0].categories, ['hospitals']);
});

test('initial load discovers Shops when Shops is selected', async () => {
  const map = new FakeMap(viewport(13));
  const providerCalls = [];
  const service = createService(providerCalls);
  let initialViewport;
  subscribeToMapViewport(map, (value) => { initialViewport = value; });

  const outcome = await executePoiDiscoveryRequest({
    service,
    bounds: initialViewport,
    categories: ['shops'],
  });

  assert.equal(outcome, 'success');
  assert.equal(providerCalls.length, 1);
  assert.deepEqual(providerCalls[0].categories, ['shops']);
});

test('initial load at eligible zoom with no selected category makes no request', async () => {
  const map = new FakeMap(viewport(13));
  const providerCalls = [];
  const service = createService(providerCalls);
  let initialViewport;
  subscribeToMapViewport(map, (value) => { initialViewport = value; });

  const outcome = await executePoiDiscoveryRequest({
    service,
    bounds: initialViewport,
    categories: [],
  });

  assert.equal(initialViewport.zoom, 13);
  assert.equal(outcome, 'ineligible');
  assert.equal(providerCalls.length, 0);
});

test('initial registration and an identical first moveend do not duplicate discovery', async () => {
  const map = new FakeMap(viewport(13));
  const providerCalls = [];
  const service = createService(providerCalls);
  const discoveryRequests = [];
  subscribeToMapViewport(map, (initialViewport) => {
    discoveryRequests.push(executePoiDiscoveryRequest({
      service,
      bounds: initialViewport,
      categories: ['shops'],
    }));
  });

  map.fire('moveend');
  const outcomes = await Promise.all(discoveryRequests);

  assert.deepEqual(outcomes, ['success']);
  assert.equal(discoveryRequests.length, 1);
  assert.equal(providerCalls.length, 1);
});

test('the first subsequent pan or zoom publishes and discovers the new viewport', async () => {
  const map = new FakeMap(viewport(13));
  const providerCalls = [];
  const service = createService(providerCalls);
  const discoveryRequests = [];
  subscribeToMapViewport(map, (nextViewport) => {
    discoveryRequests.push(executePoiDiscoveryRequest({
      service,
      bounds: nextViewport,
      categories: ['shops'],
    }));
  });
  await discoveryRequests[0];

  map.viewport = viewport(14, 0.001);
  map.fire('moveend');
  await discoveryRequests[1];

  assert.equal(discoveryRequests.length, 2);
  assert.equal(providerCalls.length, 2);
  assert.equal(providerCalls[1].bounds.zoom, 14);
  assert.equal(providerCalls[1].bounds.west, viewport(14, 0.001).west);
});

test('a cached initial viewport is reused without another provider request', async () => {
  const map = new FakeMap(viewport(13));
  const providerCalls = [];
  const service = createService(providerCalls);
  const initialResults = [];
  const firstUnsubscribe = subscribeToMapViewport(map, (initialViewport) => {
    initialResults.push(service.discover({ bounds: initialViewport, categories: ['shops'] }));
  });
  const [livePlaces] = await initialResults[0];
  firstUnsubscribe();

  const cachedResults = [];
  subscribeToMapViewport(map, (initialViewport) => {
    cachedResults.push(service.discover({ bounds: initialViewport, categories: ['shops'] }));
  });
  const [cachedPlaces] = await cachedResults[0];

  assert.equal(livePlaces.discoveryStatus, 'live');
  assert.equal(cachedPlaces.discoveryStatus, 'cached');
  assert.equal(providerCalls.length, 1);
});
