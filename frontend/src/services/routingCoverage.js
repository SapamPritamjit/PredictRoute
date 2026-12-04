export const DELHI_SEARCH_BIAS = Object.freeze({
  latitude: 28.6139,
  longitude: 77.209,
});

// Coarse rectangular extent of largest_scc_nodes.pkl, not a guarantee that
// every point inside the box is connected to a mapped road. The backend snap
// check remains authoritative for gaps and endpoint-specific snap distances.
export const ROUTING_COVERAGE = Object.freeze({
  minLatitude: 28.47939,
  maxLatitude: 28.64956,
  minLongitude: 77.08771,
  maxLongitude: 77.33879,
});

export const ROUTING_COVERAGE_BBOX = Object.freeze([
  ROUTING_COVERAGE.minLongitude,
  ROUTING_COVERAGE.minLatitude,
  ROUTING_COVERAGE.maxLongitude,
  ROUTING_COVERAGE.maxLatitude,
]);

export function isWithinRoutingCoverage(place) {
  return Number.isFinite(place?.latitude)
    && Number.isFinite(place?.longitude)
    && place.latitude >= ROUTING_COVERAGE.minLatitude
    && place.latitude <= ROUTING_COVERAGE.maxLatitude
    && place.longitude >= ROUTING_COVERAGE.minLongitude
    && place.longitude <= ROUTING_COVERAGE.maxLongitude;
}
