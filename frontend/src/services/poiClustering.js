import Supercluster from 'supercluster';
import { isValidPoi, normalizePoiBounds } from './poiDiscovery.js';

export const DEFAULT_POI_CLUSTER_OPTIONS = Object.freeze({
  radius: 48,
  maxZoom: 19,
  minZoom: 0,
  minPoints: 2,
});

function clockNow() {
  return globalThis.performance?.now?.() ?? Date.now();
}

export function uniqueValidPois(places) {
  if (!Array.isArray(places)) return [];

  const seenIds = new Set();
  const uniquePois = [];
  for (const place of places) {
    if (!isValidPoi(place) || seenIds.has(place.id)) continue;
    seenIds.add(place.id);
    uniquePois.push(place);
  }
  return uniquePois;
}

export function buildPoiClusterIndex(places, options = {}) {
  const startedAt = clockNow();
  const uniquePois = uniqueValidPois(places);
  const features = uniquePois.map((place, poiIndex) => ({
    type: 'Feature',
    geometry: {
      type: 'Point',
      coordinates: [place.longitude, place.latitude],
    },
    properties: { poiIndex },
  }));
  const index = new Supercluster({ ...DEFAULT_POI_CLUSTER_OPTIONS, ...options });
  index.load(features);

  return {
    index,
    pois: uniquePois,
    receivedCount: Array.isArray(places) ? places.length : 0,
    uniqueValidCount: uniquePois.length,
    processingMs: clockNow() - startedAt,
  };
}

export function clustersForBounds(index, bounds, zoom) {
  const normalized = normalizePoiBounds({
    south: bounds?.south,
    west: bounds?.west,
    north: bounds?.north,
    east: bounds?.east,
    zoom,
  });
  if (!normalized || !index || typeof index.getClusters !== 'function') return [];

  const { south, west, north, east } = normalized;
  if (west <= east) return index.getClusters([west, south, east, north], zoom);
  return [
    ...index.getClusters([west, south, 180, north], zoom),
    ...index.getClusters([-180, south, east, north], zoom),
  ];
}

export function poiForClusterFeature(feature, pois) {
  if (!feature || feature.properties?.cluster) return null;
  const poiIndex = feature.properties?.poiIndex;
  return Number.isInteger(poiIndex) && Array.isArray(pois) ? pois[poiIndex] ?? null : null;
}

export function poisForCluster(index, feature, pois) {
  if (!feature?.properties?.cluster || typeof index?.getLeaves !== 'function') return [];
  return index.getLeaves(feature.properties.cluster_id, Infinity)
    .map((leaf) => poiForClusterFeature(leaf, pois))
    .filter(Boolean);
}

export function selectIndividualPoi(feature, pois, onSelectPoi) {
  const place = poiForClusterFeature(feature, pois);
  if (!place || typeof onSelectPoi !== 'function') return false;
  onSelectPoi(place);
  return true;
}
