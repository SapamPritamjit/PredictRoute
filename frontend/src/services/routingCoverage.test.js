import assert from 'node:assert/strict';
import test from 'node:test';
import {
  DELHI_SEARCH_BIAS,
  isWithinRoutingCoverage,
  ROUTING_COVERAGE,
  ROUTING_COVERAGE_BBOX,
} from './routingCoverage.js';

test('uses the measured graph-node extent and central Delhi Photon bias', () => {
  assert.deepEqual(DELHI_SEARCH_BIAS, { latitude: 28.6139, longitude: 77.209 });
  assert.deepEqual(ROUTING_COVERAGE, {
    minLatitude: 28.47939,
    maxLatitude: 28.64956,
    minLongitude: 77.08771,
    maxLongitude: 77.33879,
  });
  assert.deepEqual(ROUTING_COVERAGE_BBOX, [77.08771, 28.47939, 77.33879, 28.64956]);
});

test('accepts graph-bounded points and rejects out-of-coverage geocoder results', () => {
  assert.equal(isWithinRoutingCoverage({ latitude: 28.6139, longitude: 77.209 }), true);
  assert.equal(isWithinRoutingCoverage({ latitude: 28.7, longitude: 77.209 }), false);
  assert.equal(isWithinRoutingCoverage({ latitude: 28.6139, longitude: 77.4 }), false);
});
