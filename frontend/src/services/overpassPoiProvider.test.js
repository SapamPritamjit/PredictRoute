import assert from 'node:assert/strict';
import test from 'node:test';
import {
  buildOverpassQuery,
  createOverpassPoiProvider,
  DEFAULT_MAX_POI_RESULTS,
  MAX_DISCOVERY_TIME_MS,
  normalizeOverpassElement,
} from './overpassPoiProvider.js';
import {
  createDebouncedTask,
  filterPoisByCategories,
  isPoiAreaTooLarge,
  poiBoundsAreaKm2,
  poiDiscoveryKey,
  poiMarkerPosition,
  poiMarkersForMap,
  retainPreviousPoisOnFailure,
  MAX_POI_SEARCH_AREA_KM2,
} from './poiDiscovery.js';

const bounds = { south: 28.55, west: 77.15, north: 28.65, east: 77.25, zoom: 14 };

function overpassResponse(elements, contentType = 'application/json; charset=utf-8') {
  return {
    ok: true,
    status: 200,
    headers: { get: (name) => name.toLowerCase() === 'content-type' ? contentType : null },
    text: async () => JSON.stringify({ elements }),
  };
}

function errorResponse(status, body = '', headers = {}) {
  const normalizedHeaders = Object.fromEntries(
    Object.entries(headers).map(([name, value]) => [name.toLowerCase(), value]),
  );
  return {
    ok: false,
    status,
    headers: { get: (name) => normalizedHeaders[name.toLowerCase()] ?? null },
    text: async () => body,
  };
}

test('builds category-specific Overpass queries from visible map bounds', () => {
  const query = buildOverpassQuery(bounds, ['hospitals', 'shops']);

  assert.match(query, /\[timeout:8\]/);
  assert.match(query, /nwr\["shop"\]\(28\.55,77\.15,28\.65,77\.25\);/);
  assert.match(query, /nwr\["amenity"="hospital"\]/);
  assert.match(query, /nwr\["healthcare"="hospital"\]/);
  assert.match(query, /out center tags qt 150;/);
  assert.doesNotMatch(query, /"amenity"="parking"/);
});

test('does not issue representative queries at broad city zoom', async () => {
  const broadBounds = { south: 28.2, west: 76.5, north: 29, east: 77.8, zoom: 8 };
  let requestCount = 0;
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    fetchImpl: async () => {
      requestCount += 1;
      return overpassResponse([]);
    },
  });

  assert.ok(poiBoundsAreaKm2(broadBounds) > MAX_POI_SEARCH_AREA_KM2);
  assert.equal(isPoiAreaTooLarge(broadBounds), true);
  assert.deepEqual(await provider.discover({ bounds: broadBounds, categories: ['shops'] }), []);
  assert.equal(requestCount, 0);
});

test('returns no invented POIs when broad live discovery has no results', async () => {
  const broadBounds = { south: 28.2, west: 76.5, north: 29, east: 77.8, zoom: 8 };
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    fetchImpl: async () => overpassResponse([]),
  });

  assert.deepEqual(await provider.discover({ bounds: broadBounds, categories: ['shops'] }), []);
});

test('caps the accepted POI results per cell and allows lower configuration', async () => {
  const elements = Array.from({ length: DEFAULT_MAX_POI_RESULTS + 10 }, (_, index) => ({
    type: 'node',
    id: index + 1,
    lat: 28.6,
    lon: 77.2,
    tags: { name: `Mapped shop ${index + 1}`, shop: 'supermarket' },
  }));
  const queryLimits = [];
  const fetchImpl = async (url) => {
    queryLimits.push(new URL(url).searchParams.get('data').match(/out center tags qt (\d+);/)?.[1]);
    return overpassResponse(elements);
  };
  const defaultProvider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    fetchImpl,
  });
  const configuredProvider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: 'https://overpass.example.test/api/interpreter',
    fetchImpl,
    maxResults: 12,
  });
  const overLimitProvider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    fetchImpl,
    maxResults: DEFAULT_MAX_POI_RESULTS + 10,
  });

  assert.equal((await defaultProvider.discover({ bounds, categories: ['shops'] })).length, 150);
  assert.equal((await configuredProvider.discover({ bounds, categories: ['shops'] })).length, 12);
  assert.equal((await overLimitProvider.discover({ bounds, categories: ['shops'] })).length, 150);
  assert.deepEqual(queryLimits, ['150', '12', '150']);
});

test('normalizes genuine OSM tags without fabricating names, addresses, or images', () => {
  const place = normalizeOverpassElement({
    type: 'way',
    id: 731,
    center: { lat: 28.6253, lon: 77.2197 },
    tags: {
      name: 'Janpath Market',
      amenity: 'marketplace',
      'addr:street': 'Janpath',
      'addr:city': 'New Delhi',
      image: 'https://images.example.test/janpath.jpg',
    },
  }, ['markets']);

  assert.deepEqual(place, {
    id: 'osm-way-731',
    name: 'Janpath Market',
    category: 'markets',
    latitude: 28.6253,
    longitude: 77.2197,
    position: [28.6253, 77.2197],
    address: 'Janpath, New Delhi',
    photoUrl: 'https://images.example.test/janpath.jpg',
    source: 'openstreetmap',
    osmType: 'way',
    osmId: 731,
    osmValue: 'marketplace',
  });

  const withoutImage = normalizeOverpassElement({
    type: 'node',
    id: 732,
    lat: 28.63,
    lon: 77.22,
    tags: { name: 'Mapped shop', shop: 'convenience', image: 'not-a-url' },
  }, ['shops']);
  assert.equal(withoutImage.photoUrl, null);
  assert.equal(withoutImage.address, null);
  assert.equal(withoutImage.osmValue, 'convenience');
});

test('maps each selected category to its matching Overpass selectors', () => {
  const selectors = {
    shops: /nwr\["shop"\]/,
    hospitals: /nwr\["amenity"="hospital"\].*nwr\["healthcare"="hospital"\]/,
    markets: /nwr\["amenity"="marketplace"\].*nwr\["shop"="market"\]/,
    parking: /nwr\["amenity"="parking"\]/,
  };
  for (const [category, pattern] of Object.entries(selectors)) {
    assert.match(buildOverpassQuery(bounds, [category]), pattern);
  }
});

test('classifies shops, hospitals, markets, and parking from their OSM tags', () => {
  const tagSets = [
    ['shops', { shop: 'convenience' }],
    ['hospitals', { healthcare: 'hospital' }],
    ['markets', { shop: 'market' }],
    ['parking', { amenity: 'parking' }],
  ];

  for (const [category, tags] of tagSets) {
    const place = normalizeOverpassElement({
      type: 'node',
      id: category.length,
      lat: 28.6,
      lon: 77.2,
      tags: { name: `Mapped ${category}`, ...tags },
    }, [category]);
    assert.equal(place.category, category);
  }
});

test('rejects missing names, missing coordinates, invalid IDs, and unselected categories', () => {
  assert.equal(normalizeOverpassElement({
    type: 'node', id: 1, lat: 28.6, lon: 77.2, tags: { shop: 'bakery' },
  }), null);
  assert.equal(normalizeOverpassElement({
    type: 'node', id: 2, tags: { name: 'No position', shop: 'bakery' },
  }), null);
  assert.equal(normalizeOverpassElement({
    type: 'node', id: 3, lat: 28.6, lon: 77.2, tags: { name: 'Not a place' },
  }), null);
  assert.equal(normalizeOverpassElement({
    type: 'node', id: -1, lat: 28.6, lon: 77.2, tags: { name: 'Invalid ID', shop: 'bakery' },
  }), null);
  assert.equal(normalizeOverpassElement({
    type: 'node', id: 4, lat: 28.6, lon: 77.2, tags: { name: 'Hospital', amenity: 'hospital' },
  }, ['shops']), null);
});

test('filters results by selected categories and drops invalid or incomplete POIs', () => {
  const places = [
    { id: 'shop-1', name: 'Shop', category: 'shops', latitude: 28.6, longitude: 77.2, position: [28.6, 77.2] },
    { id: 'hospital-1', name: 'Hospital', category: 'hospitals', latitude: 28.61, longitude: 77.21, position: [28.61, 77.21] },
    { id: 'market-1', name: 'Market', category: 'markets', latitude: 28.62, longitude: 77.22, position: [28.62, 77.22] },
    { id: 'parking-1', name: 'Parking', category: 'parking', latitude: 28.63, longitude: 77.23, position: [28.63, 77.23] },
    { id: 'bad-coordinate', name: 'Bad', category: 'markets', latitude: 95, longitude: 77.2, position: [95, 77.2] },
    { id: 'missing-name', category: 'markets', latitude: 28.6, longitude: 77.2, position: [28.6, 77.2] },
    { id: 'missing-position', name: 'No point', category: 'markets', latitude: 28.6, longitude: 77.2 },
  ];

  assert.deepEqual(filterPoisByCategories(places, ['shops']), [places[0]]);
  assert.deepEqual(filterPoisByCategories(places, ['hospitals']), [places[1]]);
  assert.deepEqual(filterPoisByCategories(places, ['markets']), [places[2]]);
  assert.deepEqual(filterPoisByCategories(places, ['parking']), [places[3]]);
  assert.deepEqual(filterPoisByCategories(places, []), []);
});

test('discovers places for changed bounds and caches an unchanged category/bounds request', async () => {
  let requestCount = 0;
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fetchImpl: async (url, options) => {
      requestCount += 1;
      assert.equal(options.method, 'GET');
      const query = new URL(url).searchParams.get('data');
      const isSecondArea = query.includes('(28.6,77.2,28.7,77.3)');
      return overpassResponse([{
        type: 'node',
        id: isSecondArea ? 102 : 101,
        lat: isSecondArea ? 28.7 : 28.6,
        lon: isSecondArea ? 77.3 : 77.2,
        tags: { name: isSecondArea ? 'Area Two Shop' : 'Area One Shop', shop: 'supermarket' },
      }]);
    },
  });

  const first = await provider.discover({ bounds, categories: ['shops'] });
  const firstAgain = await provider.discover({ bounds, categories: ['shops'] });
  const secondBounds = { ...bounds, south: 28.6, west: 77.2, north: 28.7, east: 77.3 };
  const second = await provider.discover({ bounds: secondBounds, categories: ['shops'] });

  assert.equal(requestCount, 2);
  assert.equal(first[0].name, 'Area One Shop');
  assert.equal(firstAgain[0].name, 'Area One Shop');
  assert.equal(second[0].name, 'Area Two Shop');
  assert.notEqual(poiDiscoveryKey(['shops'], bounds), poiDiscoveryKey(['shops'], secondBounds));
  assert.notEqual(
    poiDiscoveryKey(['shops'], bounds),
    poiDiscoveryKey(['shops'], { ...bounds, zoom: bounds.zoom + 1 }),
  );
});

test('switching categories returns only the matching real POIs', async () => {
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    fetchImpl: async (url) => {
      const query = new URL(url).searchParams.get('data');
      if (query.includes('["amenity"="hospital"]')) {
        return overpassResponse([{
          type: 'node', id: 921, lat: 28.61, lon: 77.21,
          tags: { name: 'Mapped hospital', amenity: 'hospital' },
        }]);
      }
      return overpassResponse([{
        type: 'node', id: 922, lat: 28.62, lon: 77.22,
        tags: { name: 'Mapped shop', shop: 'supermarket' },
      }]);
    },
  });

  const shops = await provider.discover({ bounds, categories: ['shops'] });
  const hospitals = await provider.discover({ bounds, categories: ['hospitals'] });

  assert.deepEqual(shops.map(({ name }) => name), ['Mapped shop']);
  assert.deepEqual(hospitals.map(({ name }) => name), ['Mapped hospital']);
});

test('deduplicates concurrent requests for unchanged bounds and categories', async () => {
  let requestCount = 0;
  let releaseResponse;
  const responseGate = new Promise((resolve) => { releaseResponse = resolve; });
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    fetchImpl: async () => {
      requestCount += 1;
      await responseGate;
      return overpassResponse([]);
    },
  });

  const firstRequest = provider.discover({ bounds, categories: ['shops'] });
  const duplicateRequest = provider.discover({ bounds, categories: ['shops'] });
  assert.equal(requestCount, 1);
  releaseResponse();
  await Promise.all([firstRequest, duplicateRequest]);
  assert.equal(requestCount, 1);
});

test('limits Overpass 429 retries and honors Retry-After', async () => {
  let requestCount = 0;
  const retryDelays = [];
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    retryBaseDelayMs: 5,
    sleep: async (delayMs) => retryDelays.push(delayMs),
    fetchImpl: async () => {
      requestCount += 1;
      if (requestCount === 1) return errorResponse(429, 'busy', { 'Retry-After': '2' });
      if (requestCount === 2) return errorResponse(429, 'still busy');
      return overpassResponse([]);
    },
  });

  await assert.rejects(
    provider.discover({ bounds, categories: ['shops'] }),
    (error) => error.status === 429,
  );

  assert.equal(requestCount, 2);
  assert.deepEqual(retryDelays, [2000]);
});

test('does not retry a 502 endpoint and reports a fallback 504 as failure', async () => {
  const retryDelays = [];
  let primaryRequests = 0;
  let fallbackRequests = 0;
  const provider = createOverpassPoiProvider({
    endpoint: 'https://primary.example.test/api/interpreter',
    fallbackEndpoint: 'https://secondary.example.test/api/interpreter',
    retryBaseDelayMs: 10,
    sleep: async (delayMs) => retryDelays.push(delayMs),
    fetchImpl: async (url) => {
      if (new URL(url).hostname === 'primary.example.test') {
        primaryRequests += 1;
        return errorResponse(502, 'gateway error');
      }
      fallbackRequests += 1;
      return errorResponse(504, '<html>Gateway Timeout</html>', { 'content-type': 'text/html' });
    },
  });

  await assert.rejects(
    provider.discover({ bounds, categories: ['shops'] }),
    (error) => error.status === 504 && error.providerFailure === true,
  );

  assert.equal(primaryRequests, 1);
  assert.equal(fallbackRequests, 1);
  assert.deepEqual(retryDelays, []);
});

test('rejects HTML responses instead of treating them as empty POI results', async () => {
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    fetchImpl: async () => overpassResponse([], 'text/html'),
  });

  await assert.rejects(
    provider.discover({ bounds, categories: ['shops'] }),
    (error) => error.code === 'INVALID_RESPONSE' && error.providerFailure === true,
  );
});

test('uses the fallback endpoint after an invalid primary response', async () => {
  const requestedHosts = [];
  const provider = createOverpassPoiProvider({
    endpoint: 'https://primary.example.test/api/interpreter',
    fallbackEndpoint: 'https://secondary.example.test/api/interpreter',
    fetchImpl: async (url) => {
      const host = new URL(url).hostname;
      requestedHosts.push(host);
      return host === 'primary.example.test'
        ? overpassResponse([], 'text/html')
        : overpassResponse([]);
    },
  });

  assert.deepEqual(await provider.discover({ bounds, categories: ['shops'] }), []);
  assert.deepEqual(requestedHosts, ['primary.example.test', 'secondary.example.test']);
});

test('enforces one deadline across primary and fallback requests and aborts the pending request', async () => {
  const requestedHosts = [];
  let fallbackSignal;
  const provider = createOverpassPoiProvider({
    endpoint: 'https://primary.example.test/api/interpreter',
    fallbackEndpoint: 'https://secondary.example.test/api/interpreter',
    maxDiscoveryTimeMs: 25,
    fetchImpl: async (url, { signal }) => {
      const host = new URL(url).hostname;
      requestedHosts.push(host);
      if (host === 'primary.example.test') return errorResponse(502, 'gateway error');
      fallbackSignal = signal;
      return new Promise(() => {});
    },
  });

  const startedAt = Date.now();
  await assert.rejects(
    provider.discover({ bounds, categories: ['shops'] }),
    (error) => error.code === 'TIMEOUT' && error.providerFailure === true,
  );

  assert.ok(Date.now() - startedAt < 500);
  assert.deepEqual(requestedHosts, ['primary.example.test', 'secondary.example.test']);
  assert.equal(fallbackSignal.aborted, true);
  assert.equal(MAX_DISCOVERY_TIME_MS, 10_000);
});

test('caller cancellation aborts the fetch and rejects without trying fallback', async () => {
  const callerController = new AbortController();
  let fetchSignal;
  let markFetchStarted;
  const fetchStarted = new Promise((resolve) => { markFetchStarted = resolve; });
  let requestCount = 0;
  const provider = createOverpassPoiProvider({
    endpoint: 'https://primary.example.test/api/interpreter',
    fallbackEndpoint: 'https://secondary.example.test/api/interpreter',
    fetchImpl: async (_url, { signal }) => {
      requestCount += 1;
      fetchSignal = signal;
      markFetchStarted();
      return new Promise(() => {});
    },
  });

  const pending = provider.discover({
    bounds,
    categories: ['shops'],
    signal: callerController.signal,
  });
  await fetchStarted;
  callerController.abort();

  await assert.rejects(pending, (error) => error.name === 'AbortError');
  assert.equal(fetchSignal.aborted, true);
  assert.equal(requestCount, 1);
});

test('caps temporary-error retries and keeps 429 from bypassing rate limits', async () => {
  let requestCount = 0;
  const retryDelays = [];
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: 'https://secondary.example.test/api/interpreter',
    maxRetries: 99,
    retryBaseDelayMs: 5,
    sleep: async (delayMs) => retryDelays.push(delayMs),
    fetchImpl: async () => {
      requestCount += 1;
      return errorResponse(429, 'rate limited');
    },
  });

  await assert.rejects(
    provider.discover({ bounds, categories: ['shops'] }),
    (error) => error.status === 429
      && /HTTP 429/.test(error.message)
      && /rate-limiting/.test(error.message),
  );
  assert.equal(requestCount, 2);
  assert.deepEqual(retryDelays, [5]);
});

test('returns genuine coordinates for named results and an empty array when no results exist', async () => {
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    fetchImpl: async (url) => {
      const query = new URL(url).searchParams.get('data');
      assert.match(query, /nwr\["amenity"="hospital"\]/);
      return overpassResponse([{
        type: 'node',
        id: 901,
        lat: 28.6312,
        lon: 77.2194,
        tags: { name: 'Mapped hospital', amenity: 'hospital' },
      }]);
    },
  });
  const places = await provider.discover({ bounds, categories: ['hospitals'] });

  assert.deepEqual(places.map(({ name, latitude, longitude, position }) => ({
    name, latitude, longitude, position,
  })), [{
    name: 'Mapped hospital',
    latitude: 28.6312,
    longitude: 77.2194,
    position: [28.6312, 77.2194],
  }]);
  assert.deepEqual(poiMarkerPosition(places[0]), [28.6312, 77.2194]);
  assert.deepEqual(poiMarkersForMap(places).map(({ place, position }) => ({
    id: place.id,
    position,
  })), [{ id: places[0].id, position: [28.6312, 77.2194] }]);
  assert.equal(poiMarkerPosition({ ...places[0], latitude: 95 }), null);
  assert.deepEqual(poiMarkersForMap([{ ...places[0], longitude: 200 }]), []);

  const emptyProvider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    fetchImpl: async () => overpassResponse([]),
  });
  assert.deepEqual(await emptyProvider.discover({ bounds, categories: ['hospitals'] }), []);
});

test('preserves previously displayed category markers after discovery failure', () => {
  const previouslyDisplayed = [
    normalizeOverpassElement({
      type: 'node', id: 701, lat: 28.6, lon: 77.2,
      tags: { name: 'Existing shop', shop: 'supermarket' },
    }, ['shops']),
    normalizeOverpassElement({
      type: 'node', id: 702, lat: 28.61, lon: 77.21,
      tags: { name: 'Existing hospital', amenity: 'hospital' },
    }, ['hospitals']),
  ];
  const retained = retainPreviousPoisOnFailure(previouslyDisplayed, ['shops']);

  assert.deepEqual(retained.map(({ id }) => id), ['osm-node-701']);
  assert.deepEqual(poiMarkersForMap(retained).map(({ place }) => place.name), ['Existing shop']);
});

test('retains successful cached places when a temporary refresh fails', async () => {
  let requestCount = 0;
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example.test/api/interpreter',
    fallbackEndpoint: null,
    maxRetries: 0,
    fetchImpl: async () => {
      requestCount += 1;
      if (requestCount > 1) return errorResponse(502, 'temporary gateway failure');
      return overpassResponse([{
        type: 'node',
        id: 801,
        lat: 28.6,
        lon: 77.2,
        tags: { name: 'Cached shop', shop: 'supermarket' },
      }]);
    },
  });

  const initialPlaces = await provider.discover({ bounds, categories: ['shops'] });
  await assert.rejects(
    provider.discover({ bounds, categories: ['shops'], forceRefresh: true }),
    (error) => error.status === 502 && error.stalePlaces?.[0]?.name === 'Cached shop',
  );
  const cachedPlaces = await provider.discover({ bounds, categories: ['shops'] });

  assert.equal(cachedPlaces[0].name, initialPlaces[0].name);
  assert.equal(requestCount, 2);
});

test('debounces changing map requests and runs only the latest bounds once', async () => {
  const calls = [];
  const debounce = createDebouncedTask(20);
  const finished = new Promise((resolve) => {
    debounce.schedule('area-one', (key) => calls.push(key));
    debounce.schedule('area-two', (key) => calls.push(key));
    debounce.schedule('area-two', (key) => calls.push(`${key}-duplicate`));
    setTimeout(resolve, 45);
  });
  await finished;

  assert.deepEqual(calls, ['area-two']);
});

test('starts a fresh provider request after cancellation instead of reusing an aborted request', async () => {
  let finishFirstRequest;
  let firstSignal;
  let requestCount = 0;
  const provider = createOverpassPoiProvider({
    endpoint: 'https://overpass.example/api/interpreter',
    fallbackEndpoint: '',
    maxDiscoveryTimeMs: 1000,
    fetchImpl: (_url, { signal }) => {
      requestCount += 1;
      if (requestCount === 1) {
        firstSignal = signal;
        return new Promise((resolve) => {
          finishFirstRequest = () => resolve(overpassResponse([{
            type: 'node',
            id: 1,
            lat: 28.6,
            lon: 77.2,
            tags: { name: 'Stale shop', shop: 'convenience' },
          }]));
        });
      }
      return Promise.resolve(overpassResponse([{
        type: 'node',
        id: 2,
        lat: 28.61,
        lon: 77.21,
        tags: { name: 'Fresh shop', shop: 'convenience' },
      }]));
    },
  });
  const caller = new AbortController();
  const firstRequest = provider.discover({ bounds, categories: ['shops'], signal: caller.signal });
  caller.abort();
  const retryRequest = provider.discover({ bounds, categories: ['shops'] });

  await assert.rejects(firstRequest, (error) => error.name === 'AbortError');
  const retriedPlaces = await retryRequest;
  assert.deepEqual(retriedPlaces.map(({ name }) => name), ['Fresh shop']);
  assert.equal(firstSignal.aborted, true);
  assert.equal(requestCount, 2);

  finishFirstRequest();
  await new Promise((resolve) => setTimeout(resolve, 0));
  const cachedPlaces = await provider.discover({ bounds, categories: ['shops'] });
  assert.deepEqual(cachedPlaces.map(({ name }) => name), ['Fresh shop']);
  assert.equal(requestCount, 2);
});
