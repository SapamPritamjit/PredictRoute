import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const mapViewSource = readFileSync(new URL('./MapView.jsx', import.meta.url), 'utf8');
const viewportReporterSource = readFileSync(new URL('./mapViewportReporter.js', import.meta.url), 'utf8');
const routeGeometrySource = readFileSync(new URL('./RouteGeometryLayer.jsx', import.meta.url), 'utf8');
const routeResultsSource = readFileSync(new URL('../RouteResults/RouteResults.jsx', import.meta.url), 'utf8');
const poiClusterSource = readFileSync(new URL('./PoiClusterLayer.jsx', import.meta.url), 'utf8');
const appSource = readFileSync(new URL('../../App.jsx', import.meta.url), 'utf8');
const nearbyHookSource = readFileSync(new URL('../../hooks/useNearbyPois.js', import.meta.url), 'utf8');
const routePlannerSource = readFileSync(new URL('../RoutePlanner/RoutePlanner.jsx', import.meta.url), 'utf8');

function mapContainerProps(source) {
  return source.match(/<MapContainer([\s\S]*?)>/)?.[1] ?? '';
}

test('publishes the Leaflet-ready viewport to the same POI state used after movement', () => {
  assert.match(appSource, /useNearbyPois\(\s*state\.routes\.length > 0 \? \[\] : state\.nearbyCategories,\s*state\.routes\.length > 0 \? null : mapBounds/);
  assert.match(appSource, /useNearbyRoutePois\(/);
  assert.match(appSource, /selectedRouteGeometry\?\.roadPositions/);
  assert.match(appSource, /setMapBounds\(\(current\) =>/);
  assert.match(nearbyHookSource, /const key = poiRequestKey\(categories, bounds\)/);
  assert.match(nearbyHookSource, /if \(!key\)/);
  assert.match(mapViewSource, /subscribeToMapViewport\(map, onViewportChange\)/);
  assert.match(viewportReporterSource, /map\.getBounds\(\)/);
  assert.match(viewportReporterSource, /map\.getZoom\(\)/);
  assert.match(viewportReporterSource, /map\.whenReady\(reportViewport\)/);
  assert.match(viewportReporterSource, /map\.on\('moveend', reportViewport\)/);
  assert.match(viewportReporterSource, /sameViewport\(lastViewport, viewport\)/);
  assert.match(nearbyHookSource, /broadZoom: isBroadPoiZoom\(bounds\?\.zoom\)/);
  assert.match(routePlannerSource, /poiBroadZoom\s*\?\s*POI_ZOOM_IN_MESSAGE/);
  assert.match(nearbyHookSource, /executePoiDiscoveryRequest\(/);
  assert.match(nearbyHookSource, /if \(signal\?\.aborted\) return 'cancelled'/);
  assert.match(nearbyHookSource, /if \(!isCurrent\(\)\) return 'stale-response'/);
  assert.match(nearbyHookSource, /useMemo\(\(\) => selectPoisForDisplay\([\s\S]*?\), \[state\.places, bounds, categories\]\)/);
  assert.match(appSource, /<MapView\s+routes=\{state\.routes\}/);
  assert.match(mapViewSource, /<RouteGeometryLayer/);
  assert.match(mapViewSource, /<PoiClusterLayer pois=\{pois\}/);
});

test('searches nearby places along selected route geometry from Route Alternatives', () => {
  assert.match(appSource, /useNearbyRoutePois\(/);
  assert.match(appSource, /selectedRouteGeometry\?\.roadPositions/);
  assert.match(appSource, /corridorMeters=\{RESOURCE_BUDGETS\.poi\.routeCorridorMeters\}/);
  assert.match(routeResultsSource, /aria-labelledby="route-nearby-heading"/);
  assert.match(routeResultsSource, /NEARBY_CATEGORIES\.map/);
  assert.match(routeResultsSource, /onNearbyCategoryToggle/);
  assert.match(routeResultsSource, /corridorMeters} m corridor/);
});

test('keeps one Leaflet map instance while route and zoom state updates', () => {
  const props = mapContainerProps(mapViewSource);
  assert.notEqual(props, '');
  assert.doesNotMatch(props, /\bkey\s*=/);
  assert.match(mapViewSource, /const MapView = memo\(function MapView/);
  assert.doesNotMatch(mapViewSource, /invalidateSize\s*\(/);
  assert.match(mapViewSource, /\[map, routeGeometries, routeEndpoints, selectedRouteId\]/);
  assert.doesNotMatch(mapViewSource, /map\.on\(['"]zoom/);
  assert.match(routeGeometrySource, /const RouteGeometryLayer = memo\(/);
  assert.match(poiClusterSource, /selectIndividualPoi\(feature, prepared\.pois/);
  assert.match(mapViewSource, /<PlaceInfoCard place=\{selectedPoi\}/);
  assert.match(mapViewSource, /<PoiClusterLayer pois=\{pois\}/);
  assert.match(poiClusterSource, /L\.layerGroup\(\)\.addTo\(map\)/);
  assert.match(poiClusterSource, /map\.on\('moveend zoomend'/);
  assert.match(poiClusterSource, /\[map, pois\]/);
  assert.match(routeGeometrySource, /<Polyline/);
  assert.match(routeGeometrySource, /routeGeometriesForRoutes\(routes, routeGeometries\)/);
  assert.match(mapViewSource, /routeGeometriesForRoutes\(routes, routeGeometries\)/);
  assert.match(mapViewSource, /routeGeometries=\{visibleRouteGeometries\}/);
  assert.match(mapViewSource, /routes\.length > 0 \? routeEndpoints : null/);
  assert.match(routeGeometrySource, /<Marker position=\{originPosition\}/);
  assert.match(routeGeometrySource, /<Marker position=\{destinationPosition\}/);
});
