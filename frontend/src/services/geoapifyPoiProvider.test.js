import assert from 'node:assert/strict';
import test from 'node:test';
import {
  createGeoapifyPoiProvider,
  sanitizePoiRequestUrl,
} from './geoapifyPoiProvider.js';

const bounds = {
  south: 28.61,
  west: 77.19,
  north: 28.63,
  east: 77.22,
  zoom: 13,
};

function geoapifyPlace(overrides = {}) {
  return {
    id: 'geoapify-place-1',
    name: 'Central Market',
    category: 'markets',
    latitude: 28.62,
    longitude: 77.21,
    position: [28.62, 77.21],
    address: 'Central Delhi',
    photoUrl: null,
    source: 'geoapify',
    geoapifyPlaceId: 'place-1',
    geoapifyCategory: 'commercial.marketplace',
    osmType: null,
    osmId: null,
    osmValue: null,
    ...overrides,
  };
}

function response(status, payload) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
  };
}

test('redacts key-like query parameters from request diagnostics', () => {
  const diagnosticUrl = sanitizePoiRequestUrl(
    '/api/pois?api_key=secret-value&bbox=77.19%2C28.61&access_token=another-secret',
  );

  assert.match(diagnosticUrl, /^\/api\/pois\?/);
  assert.match(diagnosticUrl, /api_key=%5Bredacted%5D/);
  assert.match(diagnosticUrl, /access_token=%5Bredacted%5D/);
  assert.doesNotMatch(diagnosticUrl, /secret-value|another-secret/);
});

test('queries only the backend using the visible bbox in lon-lat-lon-lat order', async () => {
  let request;
  const provider = createGeoapifyPoiProvider({
    fetchImpl: async (...args) => {
      request = args;
      return response(200, { count: 1, results: [geoapifyPlace()] });
    },
  });

  const places = await provider.discover({ bounds, categories: ['shops', 'markets'] });
  const url = new URL(request[0], 'http://localhost');

  assert.equal(url.pathname, '/api/pois');
  assert.equal(url.searchParams.get('categories'), 'markets,shops');
  assert.equal(url.searchParams.get('bbox'), '77.19,28.61,77.22,28.63');
  assert.equal(url.searchParams.get('limit'), '150');
  assert.equal(url.searchParams.has('apiKey'), false);
  assert.equal(request[1].method, 'GET');
  assert.match(request[1].headers['X-POI-Request-ID'], /^poi-\d+$/);
  assert.equal(places.length, 1);
  assert.equal(places[0].id, 'geoapify-place-1');
});

test('submits the selected route geometry and 500 m corridor only to the backend', async () => {
  let request;
  const provider = createGeoapifyPoiProvider({
    fetchImpl: async (...args) => {
      request = args;
      return response(200, { results: [geoapifyPlace()] });
    },
  });
  const routeCoordinates = [[28.61, 77.19], [28.62, 77.21], [28.63, 77.22]];

  const places = await provider.discoverAlongRoute({
    routeCoordinates,
    corridorMeters: 500,
    categories: ['shops', 'markets'],
    requestId: 'route-search-42',
  });
  const url = new URL(request[0], 'http://localhost');
  const payload = JSON.parse(request[1].body);

  assert.equal(url.pathname, '/api/pois/route');
  assert.equal(url.searchParams.get('limit'), '150');
  assert.equal(url.searchParams.has('apiKey'), false);
  assert.equal(request[1].method, 'POST');
  assert.equal(request[1].headers['X-POI-Request-ID'], 'route-search-42');
  assert.deepEqual(payload.categories, ['markets', 'shops']);
  assert.deepEqual(payload.route_geometry, {
    type: 'LineString',
    coordinates: [[77.19, 28.61], [77.21, 28.62], [77.22, 28.63]],
  });
  assert.equal(payload.corridor_meters, 500);
  assert.equal(payload.limit, 150);
  assert.equal(JSON.stringify(payload).includes('apiKey'), false);
  assert.equal(places.length, 1);
});

test('queries each UI category group with one request to the backend', async () => {
  for (const category of ['shops', 'hospitals', 'markets', 'parking']) {
    let requestCount = 0;
    let requestUrl;
    const provider = createGeoapifyPoiProvider({
      fetchImpl: async (url) => {
        requestCount += 1;
        requestUrl = new URL(url, 'http://localhost');
        return response(200, { results: [] });
      },
    });

    assert.deepEqual(await provider.discover({ bounds, categories: [category] }), []);
    assert.equal(requestCount, 1, `${category} creates one backend request`);
    assert.equal(requestUrl.searchParams.get('categories'), category);
    assert.equal(requestUrl.searchParams.get('bbox'), '77.19,28.61,77.22,28.63');
  }
});

test('passes the abort signal and rejects a request cancelled before discovery', async () => {
  const controller = new AbortController();
  let requestSignal;
  const provider = createGeoapifyPoiProvider({
    fetchImpl: async (_url, options) => {
      requestSignal = options.signal;
      return response(200, { results: [] });
    },
  });

  await provider.discover({ bounds, categories: ['shops'], signal: controller.signal });
  assert.equal(requestSignal, controller.signal);

  controller.abort();
  let calls = 0;
  const cancelledProvider = createGeoapifyPoiProvider({
    fetchImpl: async () => {
      calls += 1;
      return response(200, { results: [] });
    },
  });
  await assert.rejects(
    cancelledProvider.discover({ bounds, categories: ['shops'], signal: controller.signal }),
    (error) => error.name === 'AbortError',
  );
  assert.equal(calls, 0);
});

test('preserves cancellation while reading a successful response body', async () => {
  const controller = new AbortController();
  const provider = createGeoapifyPoiProvider({
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      json: async () => {
        controller.abort();
        const error = new Error('aborted');
        error.name = 'AbortError';
        throw error;
      },
    }),
  });

  await assert.rejects(
    provider.discover({ bounds, categories: ['shops'], signal: controller.signal }),
    (error) => error.name === 'AbortError',
  );
});

test('rejects malformed results and filters records missing valid IDs, names, or coordinates', async () => {
  const provider = createGeoapifyPoiProvider({
    fetchImpl: async () => response(200, {
      results: [
        geoapifyPlace(),
        geoapifyPlace({ id: '' }),
        geoapifyPlace({ name: ' ' }),
        geoapifyPlace({ longitude: 181, position: [28.62, 181] }),
        geoapifyPlace({ position: [0, 0] }),
      ],
    }),
  });
  const places = await provider.discover({ bounds, categories: ['markets'] });
  assert.deepEqual(places.map(({ id }) => id), ['geoapify-place-1']);

  const malformedProvider = createGeoapifyPoiProvider({
    fetchImpl: async () => response(200, { features: [] }),
  });
  await assert.rejects(
    malformedProvider.discover({ bounds, categories: ['markets'] }),
    (error) => error.code === 'INVALID_RESPONSE',
  );
});

test('reports rate limits and sanitized provider authentication errors', async () => {
  const rateLimitedProvider = createGeoapifyPoiProvider({
    fetchImpl: async () => response(429, { detail: 'Geoapify Places rate limit reached (HTTP 429).' }),
  });
  await assert.rejects(
    rateLimitedProvider.discover({ bounds, categories: ['markets'] }),
    (error) => error.status === 429 && error.code === 'RATE_LIMIT',
  );

  const authProvider = createGeoapifyPoiProvider({
    fetchImpl: async () => response(502, {
      detail: 'Geoapify Places authentication failed (HTTP 403).',
    }),
  });
  await assert.rejects(
    authProvider.discover({ bounds, categories: ['markets'] }),
    (error) => error.message.includes('HTTP 403') && !error.message.includes('secret'),
  );
});

test('reports network failures without exposing request details', async () => {
  const provider = createGeoapifyPoiProvider({
    fetchImpl: async () => {
      throw new TypeError('network failure');
    },
  });
  await assert.rejects(
    provider.discover({ bounds, categories: ['markets'] }),
    (error) => error.code === 'NETWORK' && !error.message.includes('network failure'),
  );
});
