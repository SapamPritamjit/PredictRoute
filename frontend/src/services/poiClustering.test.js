import assert from 'node:assert/strict';
import test from 'node:test';
import { filterPoisByCategories } from './poiDiscovery.js';
import {
  buildPoiClusterIndex,
  clustersForBounds,
  poisForCluster,
  selectIndividualPoi,
} from './poiClustering.js';

const bounds = { south: 28, west: 77, north: 30, east: 80 };

function poi(id, latitude, longitude, category = 'shops', name = `Place ${id}`) {
  return {
    id,
    name,
    category,
    latitude,
    longitude,
    position: [latitude, longitude],
  };
}

function clusterFeatures(places, zoom, options) {
  const { index } = buildPoiClusterIndex(places, options);
  return { index, features: clustersForBounds(index, bounds, zoom) };
}

test('forms clusters at low zoom and expands nearby POIs at street-level zoom', () => {
  const places = [
    poi('near-1', 28.6139, 77.209),
    poi('near-2', 28.614, 77.2091),
    poi('far', 29.9, 79.9),
  ];
  const lowZoom = clusterFeatures(places, 5);
  const nearbyCluster = lowZoom.features.find((feature) => (
    feature.properties.cluster && feature.properties.point_count === 2
  ));
  assert.ok(nearbyCluster, 'nearby POIs are grouped into a counted cluster');
  assert.equal(lowZoom.features.filter((feature) => feature.properties.cluster).length, 1);

  const streetLevel = clusterFeatures(places, 18);
  assert.equal(streetLevel.features.filter((feature) => feature.properties.cluster).length, 0);
  assert.equal(streetLevel.features.filter((feature) => !feature.properties.cluster).length, 3);
});

test('selects an individual marker using the original POI record', () => {
  const places = [poi('selected', 28.6139, 77.209)];
  const { features } = clusterFeatures(places, 18);
  let selected = null;

  assert.equal(selectIndividualPoi(features[0], places, (place) => { selected = place; }), true);
  assert.equal(selected, places[0]);
});

test('marker selection after a cluster refresh returns the current POI record', () => {
  const previous = poi('refreshed', 28.6139, 77.209, 'shops', 'Old mapped name');
  const current = poi('refreshed', 28.6139, 77.209, 'shops', 'Current mapped name');
  const prepared = buildPoiClusterIndex([current]);
  const feature = clustersForBounds(prepared.index, bounds, 18)[0];
  let selected = null;

  assert.equal(selectIndividualPoi(feature, prepared.pois, (place) => { selected = place; }), true);
  assert.equal(selected.name, 'Current mapped name');
  assert.notEqual(selected, previous);
});

test('category updates rebuild the index from only the selected categories', () => {
  const places = [
    poi('shop', 28.6139, 77.209, 'shops'),
    poi('hospital', 28.614, 77.2091, 'hospitals'),
  ];
  const shops = filterPoisByCategories(places, ['shops']);
  const hospitals = filterPoisByCategories(places, ['hospitals']);

  assert.deepEqual(buildPoiClusterIndex(shops).pois.map(({ id }) => id), ['shop']);
  assert.deepEqual(buildPoiClusterIndex(hospitals).pois.map(({ id }) => id), ['hospital']);
});

test('keeps distinct POIs at duplicate coordinates selectable through their cluster', () => {
  const places = [
    poi('duplicate-1', 28.6139, 77.209, 'shops', 'Corner Shop'),
    poi('duplicate-2', 28.6139, 77.209, 'shops', 'Market Arcade'),
  ];
  const { index, features } = clusterFeatures(places, 19);
  const duplicateCluster = features.find((feature) => feature.properties.cluster);

  assert.ok(duplicateCluster);
  assert.deepEqual(
    poisForCluster(index, duplicateCluster, places).map(({ name }) => name),
    ['Corner Shop', 'Market Arcade'],
  );
});

test('returns an empty index for empty, invalid, or unnamed POI records', () => {
  const unnamed = poi('unnamed', 28.6139, 77.209, 'shops', '   ');
  const invalidCoordinates = poi('invalid', 91, 200);
  const invalidPosition = { ...poi('mismatch', 28.6139, 77.209), position: [0, 0] };

  for (const places of [[], null, [null], [unnamed], [invalidCoordinates], [invalidPosition]]) {
    const prepared = buildPoiClusterIndex(places);
    assert.equal(prepared.uniqueValidCount, 0);
    assert.deepEqual(clustersForBounds(prepared.index, bounds, 5), []);
  }
});

test('deduplicates repeated IDs without dropping separately named co-located POIs', () => {
  const first = poi('same-id', 28.6139, 77.209, 'shops', 'First name');
  const repeated = poi('same-id', 28.6139, 77.209, 'shops', 'Duplicate response');
  const differentPlace = poi('different-id', 28.6139, 77.209, 'shops', 'Second place');
  const prepared = buildPoiClusterIndex([first, repeated, differentPlace]);

  assert.equal(prepared.receivedCount, 3);
  assert.equal(prepared.uniqueValidCount, 2);
  assert.deepEqual(prepared.pois.map(({ name }) => name), ['First name', 'Second place']);
});
