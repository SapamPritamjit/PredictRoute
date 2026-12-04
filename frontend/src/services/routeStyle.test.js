import assert from 'node:assert/strict';
import test from 'node:test';
import { connectorRouteStyle, roadRouteStyle } from './routeStyle.js';

test('selected route is prominent and alternatives remain visible but subdued', () => {
  const route = { color: '#6d9fa1' };
  const selected = roadRouteStyle(route, true);
  const alternative = roadRouteStyle(route, false);

  assert.equal(selected.color, route.color);
  assert.equal(selected.weight, 7);
  assert.equal(selected.opacity, 0.94);
  assert.equal(selected.dashArray, undefined);
  assert.equal(alternative.color, route.color);
  assert.equal(alternative.weight, 4);
  assert.equal(alternative.opacity, 0.48);
  assert.equal(alternative.dashArray, '6 8');
});

test('snap connectors are styled distinctly from road geometry', () => {
  const selected = connectorRouteStyle({ color: '#148b83' }, true);
  const alternative = connectorRouteStyle({ color: '#148b83' }, false);

  const selectedRoad = roadRouteStyle({ color: '#148b83' }, true);
  const alternativeRoad = roadRouteStyle({ color: '#148b83' }, false);

  assert.equal(selected.weight, 2);
  assert.equal(selected.opacity, 0.4);
  assert.equal(selected.dashArray, '2 6');
  assert.ok(selected.weight < selectedRoad.weight);
  assert.ok(selected.opacity < selectedRoad.opacity);
  assert.equal(selectedRoad.dashArray, undefined);
  assert.equal(alternative.weight, 1.5);
  assert.equal(alternative.opacity, 0.18);
  assert.equal(alternative.dashArray, '2 6');
  assert.ok(alternative.weight < alternativeRoad.weight);
});
