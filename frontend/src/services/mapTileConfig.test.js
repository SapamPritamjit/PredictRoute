import assert from 'node:assert/strict';
import test from 'node:test';
import {
  ESRI_ATTRIBUTION,
  ESRI_IMAGERY_TILE_URL,
  ESRI_MAX_NATIVE_ZOOM,
  OSM_ATTRIBUTION,
  OSM_MAX_NATIVE_ZOOM,
  OSM_MAX_ZOOM,
  OSM_TILE_URL,
  OSM_TILE_OPTIONS,
} from './mapTileConfig.js';

test('OpenStreetMap tile requests stop at the provider native zoom', () => {
  assert.equal(OSM_MAX_NATIVE_ZOOM, 19);
  assert.equal(OSM_MAX_ZOOM, OSM_MAX_NATIVE_ZOOM);
  assert.match(OSM_TILE_URL, /\{z\}\/\{x\}\/\{y\}\.png$/);
  assert.match(OSM_ATTRIBUTION, /openstreetmap\.org\/copyright/);
});

test('updates tiles during map movement with throttling and a compact adjacent buffer', () => {
  assert.deepEqual(OSM_TILE_OPTIONS, {
    keepBuffer: 1,
    updateWhenIdle: false,
    updateWhenZooming: true,
    updateInterval: 200,
  });
});

test('satellite basemap uses an attributed Esri imagery tile service without a browser API key', () => {
  assert.equal(ESRI_MAX_NATIVE_ZOOM, 19);
  assert.match(ESRI_IMAGERY_TILE_URL, /World_Imagery\/MapServer\/tile\/\{z\}\/\{y\}\/\{x\}$/);
  assert.match(ESRI_ATTRIBUTION, /Esri/);
  assert.doesNotMatch(ESRI_IMAGERY_TILE_URL, /[?&](?:key|token)=/i);
});
