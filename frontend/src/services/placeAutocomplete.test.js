import assert from 'node:assert/strict';
import test from 'node:test';
import {
  createPlaceAutocompleteSearch,
  MIN_PLACE_QUERY_LENGTH,
  moveAutocompleteActiveIndex,
} from './placeAutocomplete.js';
import { POPULAR_DELHI_PLACES } from './popularPlaces.js';
import { isWithinRoutingCoverage } from './routingCoverage.js';

const place = {
  name: 'Connaught Place',
  display_name: 'Connaught Place, New Delhi',
  latitude: 28.6315,
  longitude: 77.2167,
};

function wait(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

test('debounced searches publish suggestions with the returned coordinates', async () => {
  const states = [];
  const calls = [];
  const search = createPlaceAutocompleteSearch({
    debounceMs: 5,
    searchPlacesImpl: async (query) => {
      calls.push(query);
      return [place];
    },
  });

  search.search('Connaught', (state) => states.push(state));
  assert.equal(states.at(-1).loading, true);
  await wait(15);

  assert.deepEqual(calls, ['Connaught']);
  assert.deepEqual(states.at(-1).suggestions, [place]);
  assert.equal(states.at(-1).suggestions[0].latitude, 28.6315);
  assert.equal(states.at(-1).suggestions[0].longitude, 77.2167);
  search.cancel();
});

test('empty focus can show curated popular places without a search request', async () => {
  const calls = [];
  const states = [];
  const search = createPlaceAutocompleteSearch({
    debounceMs: 0,
    searchPlacesImpl: async (query) => {
      calls.push(query);
      return [];
    },
  });

  search.search('', (state) => states.push(state));
  await wait(5);

  assert.equal(states.at(-1).searched, false);
  assert.equal(states.at(-1).loading, false);
  assert.equal(calls.length, 0);
  assert.ok(POPULAR_DELHI_PLACES.length >= 4 && POPULAR_DELHI_PLACES.length <= 8);
  assert.ok(POPULAR_DELHI_PLACES.every((place) => (
    Number.isFinite(place.latitude)
      && Number.isFinite(place.longitude)
      && Array.isArray(place.position)
      && isWithinRoutingCoverage(place)
  )));
  search.cancel();
});

test('moves the active autocomplete option with wrapping Arrow Up and Arrow Down navigation', () => {
  assert.equal(moveAutocompleteActiveIndex(-1, 'ArrowDown', 3), 0);
  assert.equal(moveAutocompleteActiveIndex(2, 'ArrowDown', 3), 0);
  assert.equal(moveAutocompleteActiveIndex(-1, 'ArrowUp', 3), 2);
  assert.equal(moveAutocompleteActiveIndex(0, 'ArrowUp', 3), 2);
  assert.equal(moveAutocompleteActiveIndex(1, 'Enter', 3), 1);
  assert.equal(moveAutocompleteActiveIndex(0, 'ArrowDown', 0), -1);
});

test('skips short searches and reuses cached results for an unchanged query', async () => {
  const calls = [];
  const states = [];
  const search = createPlaceAutocompleteSearch({
    debounceMs: 0,
    searchPlacesImpl: async (query) => {
      calls.push(query);
      return [place];
    },
  });

  assert.equal(MIN_PLACE_QUERY_LENGTH, 3);
  search.search('De', (state) => states.push(state));
  await wait(5);
  assert.deepEqual(calls, []);

  search.search('Connaught Place', (state) => states.push(state));
  await wait(5);
  search.search('connaught place', (state) => states.push(state));
  assert.deepEqual(calls, ['Connaught Place']);
  assert.equal(states.at(-1).suggestions[0].latitude, place.latitude);
  search.cancel();
});

test('separate autocomplete coordinators do not share origin and destination results', async () => {
  const originStates = [];
  const destinationStates = [];
  const createSearch = (result) => createPlaceAutocompleteSearch({
    debounceMs: 0,
    searchPlacesImpl: async () => [result],
  });
  const originSearch = createSearch({ ...place, name: 'Origin result' });
  const destinationSearch = createSearch({ ...place, name: 'Destination result' });

  originSearch.search('Origin', (state) => originStates.push(state));
  destinationSearch.search('Destination', (state) => destinationStates.push(state));
  await wait(10);

  assert.equal(originStates.at(-1).suggestions[0].name, 'Origin result');
  assert.equal(destinationStates.at(-1).suggestions[0].name, 'Destination result');
  originSearch.cancel();
  destinationSearch.cancel();
});

test('ignores an older response when a newer query has completed', async () => {
  const pending = new Map();
  const states = [];
  const search = createPlaceAutocompleteSearch({
    debounceMs: 0,
    searchPlacesImpl: (query) => new Promise((resolve) => pending.set(query, resolve)),
  });

  search.search('Old place', (state) => states.push(state));
  await wait(5);
  search.search('New place', (state) => states.push(state));
  await wait(5);
  pending.get('New place')([{ ...place, name: 'New result' }]);
  await wait(0);
  pending.get('Old place')([{ ...place, name: 'Old result' }]);
  await wait(0);

  assert.equal(states.at(-1).query, 'New place');
  assert.deepEqual(states.at(-1).suggestions.map(({ name }) => name), ['New result']);
  assert.equal(states.some((state) => state.suggestions.some(({ name }) => name === 'Old result')), false);
  search.cancel();
});

test('caps cached suggestions and expires autocomplete entries', async () => {
  let now = 0;
  let requestCount = 0;
  const states = [];
  const search = createPlaceAutocompleteSearch({
    debounceMs: 0,
    cacheTtlMs: 20,
    maxSuggestions: 2,
    now: () => now,
    searchPlacesImpl: async () => {
      requestCount += 1;
      return [place, { ...place, name: 'Second place' }, { ...place, name: 'Third place' }];
    },
  });

  search.search('Connaught', (state) => states.push(state));
  await wait(10);
  assert.equal(states.at(-1).suggestions.length, 2);

  search.search('connaught', (state) => states.push(state));
  assert.equal(requestCount, 1);
  now = 21;
  search.search('Connaught', (state) => states.push(state));
  await wait(10);

  assert.equal(requestCount, 2);
  assert.equal(states.at(-1).suggestions.length, 2);
  search.cancel();
});

test('times out autocomplete requests and aborts their fetch signal', async () => {
  const states = [];
  let requestSignal;
  let markRequestStarted;
  const requestStarted = new Promise((resolve) => { markRequestStarted = resolve; });
  const search = createPlaceAutocompleteSearch({
    debounceMs: 0,
    requestTimeoutMs: 10,
    searchPlacesImpl: (_query, { signal }) => {
      requestSignal = signal;
      markRequestStarted();
      return new Promise(() => {});
    },
  });

  search.search('Slow place', (state) => states.push(state));
  await requestStarted;
  await wait(25);

  assert.equal(requestSignal.aborted, true);
  assert.equal(states.at(-1).error, 'Place search timed out. Try again.');
  search.cancel();
});

test('shows empty and failed place searches as completed states', async () => {
  const emptyStates = [];
  const failedStates = [];
  const emptySearch = createPlaceAutocompleteSearch({
    debounceMs: 0,
    searchPlacesImpl: async () => [],
  });
  const failedSearch = createPlaceAutocompleteSearch({
    debounceMs: 0,
    searchPlacesImpl: async () => { throw new Error('Place service unavailable'); },
  });

  emptySearch.search('Nowhere', (state) => emptyStates.push(state));
  failedSearch.search('Somewhere', (state) => failedStates.push(state));
  await wait(10);

  assert.equal(emptyStates.at(-1).searched, true);
  assert.deepEqual(emptyStates.at(-1).suggestions, []);
  assert.equal(failedStates.at(-1).error, 'Place service unavailable');
  emptySearch.cancel();
  failedSearch.cancel();
});
