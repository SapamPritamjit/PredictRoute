import assert from 'node:assert/strict';
import test from 'node:test';
import {
  getIndiaDepartureDateTime,
  PredictRouteApiError,
  canSubmitRoute,
  friendlyRouteErrorMessage,
  getRouteEligibilityMessage,
  isGraphSnapFailure,
  requestRoute,
  resolveDestination,
  resolvePlace,
  searchPlaces,
} from './predictRouteApi.js';

function jsonResponse(payload, status = 200, contentType = 'application/json') {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (name) => name.toLowerCase() === 'content-type' ? contentType : null },
    text: async () => typeof payload === 'string' ? payload : JSON.stringify(payload),
  };
}

const validRouteResponse = {
  status: 'success',
  route_options: [{
    id: 'fastest',
    route_coordinates: [[28.63, 77.22], [28.625, 77.219]],
  }],
};

test('formats departure time as a naive India-local datetime on the hour', () => {
  assert.equal(
    getIndiaDepartureDateTime(new Date('2024-08-27T02:30:00.000Z')),
    '2024-08-27 08:00',
  );
  assert.equal(
    getIndiaDepartureDateTime(new Date('2024-08-26T18:45:00.000Z')),
    '2024-08-27 00:00',
  );
});

test('uses the verified places response and rejects invalid coordinates', async () => {
  let requestedUrl;
  const results = await searchPlaces('Connaught Place', {
    fetchImpl: async (url) => {
      requestedUrl = url;
      return jsonResponse({
        results: [
          { name: 'Invalid', latitude: 95, longitude: 77 },
          { name: 'Outside graph bounds', latitude: 28.7, longitude: 77.22 },
          { name: 'Connaught Place', latitude: 28.63, longitude: 77.22 },
        ],
      });
    },
  });

  const searchUrl = new URL(requestedUrl, 'http://localhost');
  assert.equal(searchUrl.pathname, '/api/places');
  assert.equal(searchUrl.searchParams.get('q'), 'Connaught Place');
  assert.equal(searchUrl.searchParams.get('lat'), '28.6139');
  assert.equal(searchUrl.searchParams.get('lon'), '77.209');
  assert.equal(searchUrl.searchParams.get('bbox'), '77.08771,28.47939,77.33879,28.64956');
  assert.deepEqual(results.map(({ name }) => name), ['Connaught Place']);
});

test('resolves the first valid geocoding match and reports missing matches', async () => {
  const place = await resolvePlace('India Gate', {
    fetchImpl: async () => jsonResponse({
      results: [{ name: 'India Gate', latitude: 28.6129, longitude: 77.2295 }],
    }),
  });
  assert.equal(place.name, 'India Gate');

  await assert.rejects(
    resolvePlace('Unknown place', { fetchImpl: async () => jsonResponse({ results: [] }) }),
    (error) => error.code === 'geocoding_failure' && /No matching location/.test(error.message),
  );
});

test('blocks locations outside the measured graph coverage before routing', () => {
  const inCoverage = { latitude: 28.63, longitude: 77.22 };
  const outsideCoverage = { latitude: 28.7, longitude: 77.22 };

  assert.equal(canSubmitRoute(inCoverage, inCoverage), true);
  assert.equal(canSubmitRoute(outsideCoverage, inCoverage), false);
  assert.match(getRouteEligibilityMessage(outsideCoverage, inCoverage), /outside the current graph’s mapped extent/);
});

test('posts only fields accepted by the FastAPI route contract', async () => {
  let requestedUrl;
  let requestedOptions;

  const result = await requestRoute(
    { latitude: 28.63, longitude: 77.22 },
    { latitude: 28.61, longitude: 77.23 },
    {
      departureDate: new Date('2024-08-27T02:30:00.000Z'),
      fetchImpl: async (url, options) => {
        requestedUrl = url;
        requestedOptions = options;
        return jsonResponse(validRouteResponse);
      },
    },
  );

  const body = JSON.parse(requestedOptions.body);
  assert.equal(requestedUrl, '/route');
  assert.equal(requestedOptions.method, 'POST');
  assert.deepEqual(Object.keys(body), [
    'origin_lat',
    'origin_lon',
    'dest_lat',
    'dest_lon',
    'departure_datetime',
    'travel_mode',
    'energy_type',
  ]);
  assert.deepEqual(body, {
    origin_lat: 28.63,
    origin_lon: 77.22,
    dest_lat: 28.61,
    dest_lon: 77.23,
    departure_datetime: '2024-08-27 08:00',
    travel_mode: 'car',
    energy_type: 'petrol',
  });
  assert.deepEqual(result, validRouteResponse);
});

test('sends the selected travel mode and energy type without manual vehicle values', async () => {
  let routePayload;
  await requestRoute(
    { latitude: 28.63, longitude: 77.22 },
    { latitude: 28.61, longitude: 77.23 },
    {
      departureDate: new Date('2024-08-27T02:30:00.000Z'),
      travelMode: 'motorcycle',
      energyType: 'electric',
      fetchImpl: async (_url, options) => {
        routePayload = JSON.parse(options.body);
        return jsonResponse(validRouteResponse);
      },
    },
  );

  assert.equal(routePayload.travel_mode, 'motorcycle');
  assert.equal(routePayload.energy_type, 'electric');
  assert.equal(Object.hasOwn(routePayload, 'vehicle'), false);
  assert.equal(Object.hasOwn(routePayload, 'efficiency'), false);
  assert.equal(Object.hasOwn(routePayload, 'energy_price'), false);
});

test('sends selector-only requests without manual efficiency or price values', async () => {
  for (const energyType of ['petrol', 'diesel', 'electric']) {
    let routePayload;
    await requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      {
        energyType,
        fetchImpl: async (_url, options) => {
          routePayload = JSON.parse(options.body);
          return jsonResponse(validRouteResponse);
        },
      },
    );
    assert.equal(routePayload.energy_type, energyType);
    assert.equal(Object.hasOwn(routePayload, 'vehicle'), false);
    assert.equal(Object.hasOwn(routePayload, 'efficiency'), false);
    assert.equal(Object.hasOwn(routePayload, 'energy_price'), false);
  }
});

test('aborts route requests at the configured frontend deadline', async () => {
  let requestSignal;
  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      {
        requestTimeoutMs: 10,
        fetchImpl: (_url, options) => {
          requestSignal = options.signal;
          return new Promise(() => {});
        },
      },
    ),
    (error) => error.code === 'request_timeout' && /timed out/.test(error.message),
  );
  assert.equal(requestSignal.aborted, true);
});

test('requires valid route coordinates before issuing the POST request', async () => {
  let requestSent = false;
  await assert.rejects(
    requestRoute(
      { latitude: 95, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      { fetchImpl: async () => { requestSent = true; return jsonResponse(validRouteResponse); } },
    ),
    (error) => error.code === 'invalid_route_request' && /valid latitude and longitude/.test(error.message),
  );
  assert.equal(requestSent, false);
});

test('uses selected POI coordinates for Directions without geocoding its name again', async () => {
  const selectedPoi = {
    id: 'osm-node-731',
    name: 'Janpath Market',
    category: 'markets',
    latitude: 28.6253,
    longitude: 77.2197,
    source: 'openstreetmap',
  };
  const destination = await resolveDestination('Janpath Market', selectedPoi, {
    fetchImpl: async () => { throw new Error('POI destination should not be geocoded'); },
  });
  let routePayload;
  await requestRoute(
    { latitude: 28.631, longitude: 77.216 },
    destination,
    {
      departureDate: new Date('2024-08-27T02:30:00.000Z'),
      fetchImpl: async (_url, options) => {
        routePayload = JSON.parse(options.body);
        return jsonResponse(validRouteResponse);
      },
    },
  );

  assert.equal(routePayload.dest_lat, selectedPoi.latitude);
  assert.equal(routePayload.dest_lon, selectedPoi.longitude);
});

test('distinguishes an unreachable backend and the observed Vite proxy response', async () => {
  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      { fetchImpl: async () => { throw new TypeError('fetch failed'); } },
    ),
    (error) => error.code === 'backend_unavailable' && /Could not reach FastAPI/.test(error.message),
  );

  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      { fetchImpl: async () => jsonResponse('', 500, 'text/plain') },
    ),
    (error) => error.code === 'backend_unavailable'
      && error.status === 500
      && /empty text\/plain response/.test(error.message)
      && /FastAPI/.test(error.message)
      && /PREDICTROUTE_API_TARGET/.test(error.message),
  );
});

test('reports endpoint, measured distance, and limit for graph snap failures', async () => {
  let requestSent = false;
  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      {
        fetchImpl: async () => {
          requestSent = true;
          return jsonResponse({
            detail: 'Destination: selected coordinate is 2639 m from nearest graph node in the largest strongly connected component 16903 (lat=28.571, lon=77.326); this exceeds the 600 m snap radius.',
          }, 400);
        },
      },
    ),
    (error) => {
      const message = friendlyRouteErrorMessage(error);
      return requestSent
        && isGraphSnapFailure(error)
        && /destination/i.test(message)
        && /2,639 m/.test(message)
        && /600 m snap limit/.test(message)
        && !/16903|28\.571/.test(message)
        && /600 m snap radius/.test(error.responseBody);
    },
  );
});

test('distinguishes a nearby disconnected road from excessive graph distance', () => {
  const error = new PredictRouteApiError(
    'http_error',
    'Route service returned HTTP 400',
    {
      status: 400,
      responseBody: JSON.stringify({
        detail: 'Origin: selected coordinate is 625 m from nearest graph node in the largest strongly connected component 700 (lat=28.59, lon=77.14); this exceeds the 400 m snap radius. The overall nearest graph node 5912 is in a disconnected section (0 m away); the nearest connected node is outside the permitted snap limit.',
      }),
    },
  );
  const message = friendlyRouteErrorMessage(error);
  assert.match(message, /nearest road.*disconnected/i);
  assert.match(message, /625 m/);
  assert.match(message, /400 m/);
});

test('translates routing failures separately from endpoint snap failures', () => {
  const error = new PredictRouteApiError(
    'http_error',
    'Route service returned HTTP 400',
    {
      status: 400,
      responseBody: JSON.stringify({ detail: 'Routing error: UNREACHABLE' }),
    },
  );
  const message = friendlyRouteErrorMessage(error);
  assert.match(message, /No road route could be found/);
  assert.match(message, /connected path/);
  assert.doesNotMatch(message, /UNREACHABLE/);
});

test('reports HTTP errors with status and FastAPI detail', async () => {
  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      { fetchImpl: async () => jsonResponse({ detail: 'Graph artifacts not loaded' }, 503) },
    ),
    (error) => error.code === 'http_error'
      && error.status === 503
      && /HTTP 503: Graph artifacts not loaded/.test(error.message),
  );
});

test('preserves plain-text HTTP error bodies instead of misreporting them as JSON failures', async () => {
  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      { fetchImpl: async () => jsonResponse('upstream rejected the route', 502, 'text/plain') },
    ),
    (error) => error.code === 'http_error'
      && error.status === 502
      && /HTTP 502: upstream rejected the route/.test(error.message),
  );
});

test('reports invalid JSON and unexpected successful response content types', async () => {
  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      { fetchImpl: async () => jsonResponse('{broken', 200, 'application/json') },
    ),
    (error) => error.code === 'invalid_json_response' && /invalid JSON/.test(error.message),
  );

  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      { fetchImpl: async () => jsonResponse('<html>not JSON</html>', 200, 'text/html') },
    ),
    (error) => error.code === 'invalid_json_response' && /text\/html/.test(error.message),
  );
});

test('rejects invalid route response shape separately from missing geometry', async () => {
  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      { fetchImpl: async () => jsonResponse({ status: 'success', routes: [] }) },
    ),
    (error) => error.code === 'invalid_route_response' && /route_options/.test(error.message),
  );

  await assert.rejects(
    requestRoute(
      { latitude: 28.63, longitude: 77.22 },
      { latitude: 28.61, longitude: 77.23 },
      {
        fetchImpl: async () => jsonResponse({
          status: 'success',
          route_options: [{ id: 'fastest', route_coordinates: [[28.63, 77.22], [91, 77.23]] }],
        }),
      },
    ),
    (error) => error.code === 'invalid_route_geometry' && /no valid road geometry/.test(error.message),
  );
});

test('preserves typed API errors for callers', () => {
  const error = new PredictRouteApiError('invalid_route_response', 'Invalid response');
  assert.equal(error.code, 'invalid_route_response');
  assert.equal(error.status, null);
});
