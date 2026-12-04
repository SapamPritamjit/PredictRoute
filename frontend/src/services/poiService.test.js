import assert from 'node:assert/strict';
import test from 'node:test';
import { selectPoisForDisplay } from './poiDiscovery.js';
import { createPoiDiscoveryService } from './poiService.js';

const routeCoordinates = [[28.601, 77.201], [28.605, 77.205], [28.61, 77.21]];
const alternateRouteCoordinates = [[28.601, 77.201], [28.606, 77.207], [28.61, 77.21]];

const singleCellBounds = {
  south: 28.601,
  west: 77.201,
  north: 28.61,
  east: 77.21,
  zoom: 13,
};

function poi(id, latitude = 28.605, longitude = 77.205, category = 'shops') {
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

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

async function waitFor(predicate, attempts = 30) {
  for (let index = 0; index < attempts; index += 1) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  assert.fail('Timed out waiting for the provider request to start.');
}

test('caches route results by route geometry, categories, and corridor width', async () => {
  const calls = [];
  const service = createPoiDiscoveryService({
    discover: async () => [],
    discoverAlongRoute: async (request) => {
      calls.push(request);
      return [poi(`route-result-${calls.length}`)];
    },
  });
  const search = {
    routeCoordinates,
    corridorMeters: 500,
    categories: ['shops'],
  };

  const first = await service.discoverAlongRoute(search);
  const cached = await service.discoverAlongRoute(search);
  await service.discoverAlongRoute({ ...search, routeCoordinates: alternateRouteCoordinates });
  await service.discoverAlongRoute({ ...search, corridorMeters: 750 });

  assert.equal(calls.length, 3);
  assert.equal(first[0].discoveryStatus, 'live');
  assert.equal(cached[0].discoveryStatus, 'cached');
  assert.deepEqual(calls[0].routeCoordinates, routeCoordinates);
  assert.equal(calls[0].corridorMeters, 500);
});

test('preserves cached route places and reports refresh failures', async () => {
  let calls = 0;
  const service = createPoiDiscoveryService({
    discover: async () => [],
    discoverAlongRoute: async () => {
      calls += 1;
      if (calls > 1) {
        const error = new Error('provider unavailable');
        error.code = 'NETWORK';
        throw error;
      }
      return [poi('cached-route')];
    },
  });
  const search = { routeCoordinates, corridorMeters: 500, categories: ['shops'] };

  await service.discoverAlongRoute(search);
  await assert.rejects(
    service.discoverAlongRoute({ ...search, forceRefresh: true }),
    (error) => error.stalePlaces?.[0]?.id === 'cached-route'
      && error.stalePlaces[0].discoveryStatus === 'cached',
  );
  assert.equal((await service.discoverAlongRoute(search))[0].discoveryStatus, 'cached');
  assert.equal(calls, 2);
});

test('shares a route request and cancels provider work only after every consumer leaves', async () => {
  const startedSignals = [];
  const gate = deferred();
  const service = createPoiDiscoveryService({
    discover: async () => [],
    discoverAlongRoute: ({ signal }) => {
      startedSignals.push(signal);
      signal.addEventListener('abort', () => {
        const error = new Error('aborted');
        error.name = 'AbortError';
        gate.reject(error);
      }, { once: true });
      return gate.promise;
    },
  });
  const firstController = new AbortController();
  const secondController = new AbortController();
  const search = { routeCoordinates, corridorMeters: 500, categories: ['shops'] };
  const first = service.discoverAlongRoute({ ...search, signal: firstController.signal });
  await waitFor(() => startedSignals.length === 1);
  const second = service.discoverAlongRoute({ ...search, signal: secondController.signal });
  firstController.abort();

  await assert.rejects(first, (error) => error.name === 'AbortError');
  assert.equal(startedSignals[0].aborted, false);
  gate.resolve([poi('shared-route')]);
  assert.deepEqual((await second).map(({ id }) => id), ['shared-route']);
  assert.equal(startedSignals.length, 1);
});

test('times out and aborts stalled route-corridor provider work', async () => {
  let requestSignal;
  const service = createPoiDiscoveryService({
    discover: async () => [],
    discoverAlongRoute: ({ signal }) => {
      requestSignal = signal;
      return new Promise(() => {});
    },
  }, { requestTimeoutMs: 10 });

  await assert.rejects(
    service.discoverAlongRoute({
      routeCoordinates,
      corridorMeters: 500,
      categories: ['shops'],
    }),
    (error) => error.code === 'TIMEOUT',
  );
  assert.equal(requestSignal.aborted, true);
});

test('does not call the POI provider before category selection or neighborhood zoom', async () => {
  let requests = 0;
  const service = createPoiDiscoveryService({
    discover: async () => {
      requests += 1;
      return [];
    },
  });

  assert.deepEqual(await service.discover({ bounds: singleCellBounds, categories: [] }), []);
  assert.deepEqual(await service.discover({
    bounds: { ...singleCellBounds, zoom: 11 },
    categories: ['shops'],
  }), []);
  assert.equal(requests, 0);
});

test('makes one bounded request per viewport and caches identical viewports', async () => {
  const calls = [];
  const service = createPoiDiscoveryService({
    discover: async ({ bounds, categories }) => {
      calls.push({ bounds, categories });
      return [poi('duplicate-from-neighboring-cells')];
    },
  });
  const firstBounds = { ...singleCellBounds, west: 77.201, east: 77.351 };
  const overlappingBounds = { ...singleCellBounds, west: 77.251, east: 77.401 };

  const first = await service.discover({ bounds: firstBounds, categories: ['shops'] });
  const second = await service.discover({ bounds: overlappingBounds, categories: ['shops'] });
  await service.discover({ bounds: firstBounds, categories: ['shops'] });

  assert.equal(calls.length, 2);
  assert.equal(first.length, 1);
  assert.equal(second.length, 1);
  assert.equal(new Set(second.map(({ id }) => id)).size, 1);
  assert.ok(calls.every(({ categories }) => categories.includes('shops')));
  assert.ok(calls.every(({ bounds }) => (
    bounds.south >= firstBounds.south
      && bounds.north <= firstBounds.north
      && bounds.west >= firstBounds.west
      && bounds.east <= overlappingBounds.east
  )));
});

test('renders only places within the visible window even when cached cells extend beyond it', async () => {
  const service = createPoiDiscoveryService({
    discover: async () => [
      poi('inside', 28.605, 77.205),
      poi('outside', 28.7, 77.4),
    ],
  });
  const places = await service.discover({ bounds: singleCellBounds, categories: ['shops'] });

  assert.deepEqual(
    selectPoisForDisplay(places, { bounds: singleCellBounds, categories: ['shops'] }).map(({ id }) => id),
    ['inside'],
  );
});

test('shares in-flight cell requests and cancels only after the last consumer leaves', async () => {
  const started = [];
  const gates = [];
  const service = createPoiDiscoveryService({
    discover: ({ signal }) => {
      const gate = deferred();
      started.push(signal);
      gates.push(gate);
      signal.addEventListener('abort', () => {
        const error = new Error('aborted');
        error.name = 'AbortError';
        gate.reject(error);
      }, { once: true });
      return gate.promise;
    },
  });
  const firstController = new AbortController();
  const secondController = new AbortController();
  const first = service.discover({
    bounds: singleCellBounds,
    categories: ['shops'],
    signal: firstController.signal,
  });
  await waitFor(() => started.length === 1);
  const second = service.discover({
    bounds: singleCellBounds,
    categories: ['shops'],
    signal: secondController.signal,
  });
  firstController.abort();

  await assert.rejects(first, (error) => error.name === 'AbortError');
  assert.equal(started[0].aborted, false);
  gates[0].resolve([poi('shared')]);
  assert.deepEqual((await second).map(({ id }) => id), ['shared']);
});

test('recovers after a provider failure and preserves cached data on refresh failure', async () => {
  let calls = 0;
  const service = createPoiDiscoveryService({
    discover: async () => {
      calls += 1;
      if (calls === 1) throw new Error('temporary provider failure');
      if (calls === 3) throw new Error('refresh unavailable');
      return [poi('recovered')];
    },
  });

  await assert.rejects(
    service.discover({ bounds: singleCellBounds, categories: ['shops'] }),
    (error) => error.failedCellCount === 1 && error.stalePlaces.length === 0,
  );
  const recovered = await service.discover({ bounds: singleCellBounds, categories: ['shops'] });
  assert.equal(recovered[0].id, 'recovered');
  await assert.rejects(
    service.discover({ bounds: singleCellBounds, categories: ['shops'], forceRefresh: true }),
    (error) => error.stalePlaces?.[0]?.id === 'recovered',
  );
  assert.equal((await service.discover({ bounds: singleCellBounds, categories: ['shops'] }))[0].id, 'recovered');
  assert.equal(calls, 3);
});

test('enforces per-cell fetched limits, cache cell/POI budgets, and cache expiration', async () => {
  let now = 1000;
  let calls = 0;
  const service = createPoiDiscoveryService({
    discover: async () => {
      calls += 1;
      return [poi('one'), poi('two'), poi('three')];
    },
  }, {
    now: () => now,
    cacheTtlMs: 50,
    cacheMaxCells: 1,
    cacheMaxPois: 2,
    fetchedPerCell: 2,
  });

  const first = await service.discover({ bounds: singleCellBounds, categories: ['shops'] });
  assert.equal(first.length, 2);
  assert.deepEqual(service.getCacheStats(), { cells: 1, pois: 2, inFlight: 0 });
  await service.discover({ bounds: singleCellBounds, categories: ['shops'] });
  assert.equal(calls, 1);

  now += 51;
  await service.discover({ bounds: singleCellBounds, categories: ['shops'] });
  assert.equal(calls, 2);
  assert.deepEqual(service.getCacheStats(), { cells: 1, pois: 2, inFlight: 0 });
});

test('times out stalled POI requests and aborts the provider signal', async () => {
  let requestSignal;
  const service = createPoiDiscoveryService({
    discover: (_request) => {
      requestSignal = _request.signal;
      return new Promise(() => {});
    },
  }, { requestTimeoutMs: 10 });

  await assert.rejects(
    service.discover({ bounds: singleCellBounds, categories: ['shops'] }),
    (error) => error.failedCellCount === 1 && error.cause?.code === 'TIMEOUT',
  );
  assert.equal(requestSignal.aborted, true);
  assert.equal(service.getCacheStats().inFlight, 0);
});

test('limits simultaneous external requests to the configured concurrency', async () => {
  let active = 0;
  let maximumActive = 0;
  const service = createPoiDiscoveryService({
    discover: async () => {
      active += 1;
      maximumActive = Math.max(maximumActive, active);
      await new Promise((resolve) => setTimeout(resolve, 2));
      active -= 1;
      return [poi('limited')];
    },
  }, { maxConcurrentRequests: 1 });

  await service.discover({
    bounds: { ...singleCellBounds, west: 77.201, east: 77.351 },
    categories: ['shops'],
  });
  assert.equal(maximumActive, 1);
});

test('rejects overly broad windows instead of querying the whole city', async () => {
  let requests = 0;
  const service = createPoiDiscoveryService({
    discover: async () => {
      requests += 1;
      return [];
    },
  });

  await assert.rejects(
    service.discover({
      bounds: { south: 28.2, west: 76.5, north: 29, east: 77.8, zoom: 13 },
      categories: ['shops'],
    }),
    (error) => error.code === 'AREA_TOO_LARGE',
  );
  assert.equal(requests, 0);
});

test('enforces one overall deadline for a viewport request and aborts provider work', async () => {
  const startedSignals = [];
  let requestCount = 0;
  const service = createPoiDiscoveryService({
    discover: ({ signal }) => {
      requestCount += 1;
      startedSignals.push(signal);
      return new Promise((resolve, reject) => {
        signal.addEventListener('abort', () => {
          const error = new Error('aborted');
          error.name = 'AbortError';
          reject(error);
        }, { once: true });
      });
    },
  }, { maxConcurrentRequests: 1, requestTimeoutMs: 200 });
  const startedAt = Date.now();

  await assert.rejects(
    service.discover({
      bounds: { ...singleCellBounds, west: 77.201, east: 77.351 },
      categories: ['shops'],
    }),
    (error) => error.code === 'TIMEOUT' && error.cause?.code === 'TIMEOUT',
  );

  assert.ok(Date.now() - startedAt < 260, 'the viewport request shares the 200 ms deadline');
  assert.equal(requestCount, 1, 'a normal viewport produces one provider request');
  assert.ok(startedSignals.some((signal) => signal.aborted), 'active provider work is cancelled at the deadline');
});

test('restarts an aborted viewport request and ignores its late response', async () => {
  const firstResponse = deferred();
  const firstController = new AbortController();
  let firstSignal;
  let requestCount = 0;
  const service = createPoiDiscoveryService({
    discover: ({ signal }) => {
      requestCount += 1;
      if (requestCount === 1) {
        firstSignal = signal;
        return firstResponse.promise;
      }
      return Promise.resolve([poi('fresh')]);
    },
  }, { requestTimeoutMs: 1000 });
  const firstRequest = service.discover({
    bounds: singleCellBounds,
    categories: ['shops'],
    signal: firstController.signal,
  });
  await waitFor(() => requestCount === 1);

  firstController.abort();
  await assert.rejects(firstRequest, (error) => error.name === 'AbortError');
  const retriedPlaces = await service.discover({ bounds: singleCellBounds, categories: ['shops'] });
  assert.deepEqual(retriedPlaces.map(({ id }) => id), ['fresh']);
  assert.equal(firstSignal.aborted, true);
  assert.equal(requestCount, 2);

  firstResponse.resolve([poi('stale')]);
  await new Promise((resolve) => setTimeout(resolve, 0));
  const cachedPlaces = await service.discover({ bounds: singleCellBounds, categories: ['shops'] });
  assert.deepEqual(cachedPlaces.map(({ id }) => id), ['fresh']);
  assert.equal(requestCount, 2, 'the late cancelled response cannot replace fresh cached results');
});

test('queries Shops, Hospitals, Markets, and Parking independently with one visible viewport request', async () => {
  for (const category of ['shops', 'hospitals', 'markets', 'parking']) {
    const calls = [];
    const service = createPoiDiscoveryService({
      discover: async (request) => {
        calls.push(request);
        return [];
      },
    });

    assert.deepEqual(await service.discover({
      bounds: singleCellBounds,
      categories: [category],
      requestId: `test-${category}`,
    }), []);
    assert.equal(calls.length, 1, `${category} uses one provider call`);
    assert.deepEqual(calls[0].categories, [category]);
    assert.deepEqual(calls[0].bounds, singleCellBounds);
    assert.equal(calls[0].requestId, `test-${category}-1`);
  }
});

test('enforces the total result cap even when the provider returns more than the limit', async () => {
  const service = createPoiDiscoveryService({
    discover: async () => Array.from({ length: 200 }, (_, index) => poi(`bounded-${index}`)),
  });

  const places = await service.discover({ bounds: singleCellBounds, categories: ['shops'] });
  assert.equal(places.length, 150);
});

test('publishes results from a completed visible antimeridian window before its peer settles', async () => {
  const responses = [deferred(), deferred()];
  const calls = [];
  const progress = [];
  const service = createPoiDiscoveryService({
    discover: (request) => {
      calls.push(request);
      return responses[calls.length - 1].promise;
    },
  });
  const bounds = { south: 10, west: 179.99, north: 10.01, east: -179.99, zoom: 13 };
  const request = service.discover({
    bounds,
    categories: ['shops'],
    onProgress: (places) => progress.push(places.map(({ id }) => id)),
  });

  await waitFor(() => calls.length === 2);
  assert.deepEqual(calls.map(({ bounds: queryBounds }) => [queryBounds.west, queryBounds.east]), [
    [179.99, 180],
    [-180, -179.99],
  ]);
  responses[0].resolve([poi('east-window', 10.005, 179.995)]);
  await waitFor(() => progress.length > 0);
  assert.deepEqual(progress.at(-1), ['east-window']);

  responses[1].resolve([poi('west-window', 10.005, -179.995)]);
  assert.deepEqual((await request).map(({ id }) => id), ['east-window', 'west-window']);
});
