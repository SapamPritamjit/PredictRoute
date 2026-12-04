import assert from 'node:assert/strict';
import test from 'node:test';
import { initialRouteState, routeReducer } from '../store/routeReducer.js';
import { POPULAR_DELHI_PLACES } from './popularPlaces.js';
import { requestRoute, searchPlaces } from './predictRouteApi.js';

const lotusTempleRoad = {
  name: 'Lotus Temple Road',
  display_name: 'Lotus Temple Road, Central, South East Delhi, Delhi, India',
  latitude: 28.5497028,
  longitude: 77.2585025,
  place_type: 'street',
  osm_type: 'W',
};
const connaughtPlace = {
  name: 'Connaught Place',
  display_name: 'Connaught Place, New Delhi',
  latitude: 28.6315,
  longitude: 77.2167,
};

function jsonResponse(payload) {
  return {
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    text: async () => JSON.stringify(payload),
  };
}

test('curated Lotus Temple suggestion is the road-level Photon coordinate', () => {
  const suggestion = POPULAR_DELHI_PLACES.find(
    (place) => place.name === 'Lotus Temple Road',
  );

  assert.ok(suggestion);
  assert.equal(suggestion.latitude, lotusTempleRoad.latitude);
  assert.equal(suggestion.longitude, lotusTempleRoad.longitude);
});

test('selecting the Photon Lotus Temple Road result submits its coordinates', async () => {
  const searchResults = await searchPlaces('Lotus Temple Road', {
    fetchImpl: async (url) => {
      const requestUrl = new URL(url, 'http://localhost');
      assert.equal(requestUrl.searchParams.get('q'), 'Lotus Temple Road');
      return jsonResponse({ results: [lotusTempleRoad] });
    },
  });
  assert.equal(searchResults[0].name, 'Lotus Temple Road');

  let state = routeReducer(initialRouteState, {
    type: 'select-location',
    field: 'origin',
    place: searchResults[0],
  });
  state = routeReducer(state, {
    type: 'select-location',
    field: 'destination',
    place: connaughtPlace,
  });

  let routePayload;
  const response = await requestRoute(state.originPlace, state.destinationPlace, {
    departureDate: new Date('2024-08-27T02:30:00.000Z'),
    fetchImpl: async (_url, options) => {
      routePayload = JSON.parse(options.body);
      return jsonResponse({
        status: 'success',
        route_options: [{
          id: 'fastest',
          route_coordinates: [[28.5497, 77.2585], [28.6315, 77.2167]],
        }],
      });
    },
  });

  assert.equal(response.status, 'success');
  assert.equal(routePayload.origin_lat, lotusTempleRoad.latitude);
  assert.equal(routePayload.origin_lon, lotusTempleRoad.longitude);
  assert.equal(routePayload.dest_lat, connaughtPlace.latitude);
  assert.equal(routePayload.dest_lon, connaughtPlace.longitude);
});
