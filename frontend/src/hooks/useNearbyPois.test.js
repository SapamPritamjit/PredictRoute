import assert from 'node:assert/strict';
import test from 'node:test';
import {
  executePoiDiscoveryRequest,
  executePoiRouteDiscoveryRequest,
} from './useNearbyPois.js';
import { poiRequestKey } from '../services/poiDiscovery.js';

const bounds = {
  south: 28.61,
  west: 77.19,
  north: 28.63,
  east: 77.22,
  zoom: 13,
};

function place(id, category = 'shops') {
  return {
    id,
    name: `Place ${id}`,
    category,
    latitude: 28.62,
    longitude: 77.21,
    position: [28.62, 77.21],
  };
}

function deferred() {
  let resolve;
  const promise = new Promise((resolvePromise) => {
    resolve = resolvePromise;
  });
  return { promise, resolve };
}

test('discovers places against the selected route corridor and rejects stale results', async () => {
  const routeCoordinates = [[28.61, 77.19], [28.62, 77.21]];
  const received = [];
  let current = true;
  const request = {
    service: {
      discoverAlongRoute: async (search) => {
        assert.deepEqual(search.routeCoordinates, routeCoordinates);
        assert.equal(search.corridorMeters, 500);
        assert.deepEqual(search.categories, ['shops']);
        return [place('along-route')];
      },
    },
    routeCoordinates,
    corridorMeters: 500,
    categories: ['shops'],
    onResult: (places) => received.push(...places),
  };

  assert.equal(await executePoiRouteDiscoveryRequest(request), 'success');
  assert.deepEqual(received.map(({ id }) => id), ['along-route']);
  current = false;
  assert.equal(await executePoiRouteDiscoveryRequest({
    ...request,
    isCurrent: () => current,
  }), 'stale-response');
  assert.deepEqual(received.map(({ id }) => id), ['along-route']);
});

test('does not request POIs below the discovery zoom threshold', async () => {
  let requests = 0;
  const outcome = await executePoiDiscoveryRequest({
    service: { discover: async () => { requests += 1; return []; } },
    bounds: { ...bounds, zoom: 12.99 },
    categories: ['shops'],
  });

  assert.equal(outcome, 'ineligible');
  assert.equal(requests, 0);
});

test('starts discovery at the zoom threshold', async () => {
  const requests = [];
  const received = [];
  const outcome = await executePoiDiscoveryRequest({
    service: {
      discover: async (request) => {
        requests.push(request);
        return [place('at-threshold')];
      },
    },
    bounds,
    categories: ['shops'],
    onResult: (places) => received.push(...places),
  });

  assert.equal(outcome, 'success');
  assert.equal(requests.length, 1);
  assert.equal(requests[0].bounds.zoom, 13);
  assert.deepEqual(received.map(({ id }) => id), ['at-threshold']);
});

test('changing categories at eligible zoom starts discovery for the new category', async () => {
  const requests = [];
  const service = {
    discover: async ({ categories, ...request }) => {
      requests.push({ categories, ...request });
      return [place(`result-${categories[0]}`, categories[0])];
    },
  };

  assert.notEqual(poiRequestKey(['shops'], bounds), poiRequestKey(['hospitals'], bounds));
  assert.equal(await executePoiDiscoveryRequest({ service, bounds, categories: ['shops'] }), 'success');
  assert.equal(await executePoiDiscoveryRequest({ service, bounds, categories: ['hospitals'] }), 'success');

  assert.deepEqual(requests.map(({ categories }) => categories), [['shops'], ['hospitals']]);
});

test('moving the map at eligible zoom starts discovery for the new bounds', async () => {
  const requests = [];
  const service = {
    discover: async (request) => {
      requests.push(request);
      return [];
    },
  };
  const movedBounds = {
    ...bounds,
    south: bounds.south + 0.001,
    west: bounds.west + 0.001,
    north: bounds.north + 0.001,
    east: bounds.east + 0.001,
  };

  assert.notEqual(poiRequestKey(['shops'], bounds), poiRequestKey(['shops'], movedBounds));
  assert.equal(await executePoiDiscoveryRequest({ service, bounds, categories: ['shops'] }), 'success');
  assert.equal(await executePoiDiscoveryRequest({ service, bounds: movedBounds, categories: ['shops'] }), 'success');

  assert.equal(requests.length, 2);
  assert.deepEqual(requests.map(({ bounds: requestBounds }) => requestBounds), [bounds, movedBounds]);
});

test('a stale response cannot replace results from a newer discovery', async () => {
  const olderResponse = deferred();
  const newerResponse = deferred();
  let olderIsCurrent = true;
  let visiblePlaces = [];
  const olderRequest = executePoiDiscoveryRequest({
    service: { discover: () => olderResponse.promise },
    bounds,
    categories: ['shops'],
    isCurrent: () => olderIsCurrent,
    onResult: (places) => { visiblePlaces = places; },
  });
  const newerRequest = executePoiDiscoveryRequest({
    service: { discover: () => newerResponse.promise },
    bounds: { ...bounds, east: bounds.east + 0.001 },
    categories: ['shops'],
    onResult: (places) => { visiblePlaces = places; },
  });

  newerResponse.resolve([place('newer')]);
  assert.equal(await newerRequest, 'success');
  olderIsCurrent = false;
  olderResponse.resolve([place('older')]);

  assert.equal(await olderRequest, 'stale-response');
  assert.deepEqual(visiblePlaces.map(({ id }) => id), ['newer']);
});

test('forwards progressive results before discovery settles', async () => {
  const partialResults = [];
  const outcome = await executePoiDiscoveryRequest({
    service: {
      discover: async ({ onProgress }) => {
        onProgress([place('partial')]);
        return [place('partial'), place('complete')];
      },
    },
    bounds,
    categories: ['shops'],
    onProgress: (places) => partialResults.push(places.map(({ id }) => id)),
  });

  assert.equal(outcome, 'success');
  assert.deepEqual(partialResults, [['partial']]);
});

test('cancels an obsolete request when its category or viewport changes', async () => {
  const controller = new AbortController();
  let providerSignal;
  const request = executePoiDiscoveryRequest({
    service: {
      discover: ({ signal }) => new Promise((_resolve, reject) => {
        providerSignal = signal;
        signal.addEventListener('abort', () => {
          const error = new Error('aborted');
          error.name = 'AbortError';
          reject(error);
        }, { once: true });
      }),
    },
    bounds,
    categories: ['shops'],
    signal: controller.signal,
  });

  await new Promise((resolve) => setTimeout(resolve, 0));
  controller.abort('category changed');
  assert.equal(await request, 'cancelled');
  assert.equal(providerSignal.aborted, true);
});

test('reports provider errors through the failure callback without treating them as empty results', async () => {
  const providerError = Object.assign(new Error('provider unavailable'), { code: 'NETWORK' });
  let receivedError;
  const outcome = await executePoiDiscoveryRequest({
    service: { discover: async () => { throw providerError; } },
    bounds,
    categories: ['shops'],
    onFailure: (error) => { receivedError = error; },
  });

  assert.equal(outcome, 'failure');
  assert.equal(receivedError, providerError);
});
