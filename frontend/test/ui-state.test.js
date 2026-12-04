import assert from "node:assert/strict";
import test from "node:test";
import "../ui-state.js";
const {
  buildRouteRequestPayload,
  createNearbyDiscoveryState,
  createPlaceDetailsState,
  describeRouteSource,
  describeSnapFailure,
  resolveMapLayer
} = globalThis.PredictRouteUiState;

test("departure datetime is initialized as an IST wall-clock value", () => {
  assert.equal(
    globalThis.PredictRouteUiState.toIstDateTimeLocal(new Date("2024-08-27T02:30:59.000Z")),
    "2024-08-27T08:00"
  );
  assert.equal(
    globalThis.PredictRouteUiState.toIstDateTimeLocal(new Date("2024-08-26T20:00:00.000Z")),
    "2024-08-27T01:00"
  );
});

test("map layer selection preserves Street and configured Satellite behavior", () => {
  assert.deepEqual(resolveMapLayer("street", true, "satellite"), { activeLayer: "street", message: "" });
  assert.deepEqual(resolveMapLayer("satellite", true, "street"), { activeLayer: "satellite", message: "" });
  const unavailable = resolveMapLayer("satellite", false, "street");
  assert.equal(unavailable.activeLayer, "street");
  assert.match(unavailable.message, /restricted public Esri API key/);
});

test("autocomplete invalidates older responses for newer and cleared input", () => {
  const state = globalThis.PredictRouteUiState.createAutocompleteRequestState();
  const firstGeneration = state.updateQuery("Connaught Place");
  const firstRequest = state.beginRequest("Connaught Place", firstGeneration);
  assert.equal(state.isCurrent(firstRequest, "Connaught Place"), true);

  const secondGeneration = state.updateQuery("India Gate");
  const secondRequest = state.beginRequest("India Gate", secondGeneration);
  assert.equal(state.isCurrent(firstRequest, "India Gate"), false);
  assert.equal(state.isCurrent(secondRequest, "India Gate"), true);

  state.updateQuery("");
  assert.equal(state.isCurrent(secondRequest, ""), false);
  assert.equal(state.beginRequest("India Gate", secondGeneration), null);
});

test("route request serialization preserves selected place latitude and longitude", () => {
  assert.deepEqual(buildRouteRequestPayload(
    { lat: 28.5533633, lon: 77.2586061 },
    { lat: 28.6317695, lon: 77.2193804 },
    "2024-08-27 08:00"
  ), {
    origin_lat: 28.5533633,
    origin_lon: 77.2586061,
    dest_lat: 28.6317695,
    dest_lon: 77.2193804,
    departure_datetime: "2024-08-27 08:00"
  });
});

test("only successful backend responses are labeled as API routes", () => {
  assert.deepEqual(describeRouteSource(200, { status: "success", route: [] }), {
    kind: "api", label: "API route"
  });
  assert.equal(describeRouteSource(400, { detail: "snap radius exceeded" }), null);
  assert.equal(describeRouteSource(200, { status: "error" }), null);
  assert.equal(describeRouteSource(0, null), null);
});

test("snap errors identify the graph gap without suggesting a larger radius", () => {
  const message = describeSnapFailure(
    "Origin: nearest graph node is 516 m away, exceeds the 400 m snap radius."
  );
  assert.match(message, /not close enough to a supported road/);
  assert.match(message, /516 m away/);
  assert.match(message, /supported limit is 400 m/);
  assert.match(message, /Choose another autocomplete result/);
  assert.equal(describeSnapFailure("Routing error: UNREACHABLE"), null);
});

test("changing departure invalidates an in-flight route response", () => {
  const state = globalThis.PredictRouteUiState.createRouteRequestState();
  const request = state.begin();
  assert.equal(state.isCurrent(request), true);
  state.invalidate();
  assert.equal(state.isCurrent(request), false);
  assert.equal(state.isCurrent(state.begin()), true);
});

test("traffic badge follows selected route coverage instead of the primary route", () => {
  const describe = globalThis.PredictRouteUiState.describeRouteTraffic;
  assert.deepEqual(describe({
    traffic_source: "historical_fallback",
    traffic_coverage_status: "none",
    traffic_coverage_percent: 0
  }, { trafficSource: "tomtom_live", trafficCoveragePercent: 100 }), {
    className: "nav-traffic-historical",
    label: "Historical traffic data — 0% route coverage"
  });
  assert.deepEqual(describe({
    traffic_source: "mixed",
    traffic_coverage_status: "partial",
    traffic_coverage_percent: 50
  }, { trafficSource: "tomtom_live", trafficCoveragePercent: 100 }), {
    className: "nav-traffic-mixed",
    label: "Mixed live and historical traffic data — 50% route coverage"
  });
});

test("traffic badge retains top-level compatibility for legacy route responses", () => {
  assert.deepEqual(globalThis.PredictRouteUiState.describeRouteTraffic(null, {
    trafficSource: "tomtom_live", trafficCoveragePercent: 100
  }), {
    className: "nav-traffic-live",
    label: "Live traffic data — 100% route coverage"
  });
});

test("connector note clarifies excluded endpoint contributions only when present", () => {
  const describe = globalThis.PredictRouteUiState.describeConnectorExclusion;
  assert.equal(describe({
    origin_connector_distance_m: 125,
    destination_connector_distance_m: 275,
    eta_includes_connectors: false
  }, {}), "Distance and ETA exclude 400 m of straight-line endpoint connectors shown on the map.");
  assert.equal(describe({
    origin_connector_distance_m: 0,
    destination_connector_distance_m: 0,
    eta_includes_connectors: false
  }, {}), "");
  assert.equal(describe(null, {
    origin_connector_distance_m: 0.4,
    destination_connector_distance_m: 0,
    eta_includes_connectors: false
  }), "Distance and ETA exclude <1 m of straight-line endpoint connectors shown on the map.");
});

test("category selection toggles one supported nearby category at a time", () => {
  const state = createNearbyDiscoveryState();
  assert.equal(state.getCategory(), null);
  assert.equal(state.selectCategory("shops"), "shops");
  assert.equal(state.getCategoryLabel("shops"), "Shops");
  assert.equal(state.selectCategory("hospitals"), "hospitals");
  assert.equal(state.selectCategory("hospitals"), null);
  assert.equal(state.selectCategory("unknown"), false);
});

test("viewport discovery builds a bounded request only at the minimum zoom", () => {
  const state = createNearbyDiscoveryState();
  state.selectCategory("parking");
  assert.deepEqual(state.viewportRequest({ west: 77.1, south: 28.5, east: 77.3, north: 28.7 }, 11, 12), {
    state: "zoom", category: "parking", minZoom: 12
  });
  assert.deepEqual(state.viewportRequest({ west: 77.1, south: 28.5, east: 77.3, north: 28.7 }, 13, 12), {
    state: "ready", category: "parking", west: 77.1, south: 28.5, east: 77.3, north: 28.7
  });
  assert.equal(state.viewportRequest({ west: 77.3, south: 28.5, east: 77.1, north: 28.7 }, 13, 12).state, "invalid");
});

test("starting a new viewport request makes old responses stale", () => {
  const state = createNearbyDiscoveryState();
  const oldRequest = state.beginRequest();
  const newRequest = state.beginRequest();
  assert.equal(state.isCurrentRequest(oldRequest), false);
  assert.equal(state.isCurrentRequest(newRequest), true);
  state.cancelRequest();
  assert.equal(state.isCurrentRequest(newRequest), false);
});

test("empty viewport results have an explicit empty state", () => {
  const state = createNearbyDiscoveryState();
  state.selectCategory("markets");
  assert.deepEqual(state.describeResults(0), {
    state: "empty", message: "No nearby markets found in this viewport."
  });
  assert.deepEqual(state.describeResults(2), { state: "results", message: "2 nearby places found." });
  assert.deepEqual(state.describeError("Provider unavailable"), {
    state: "error", message: "Provider unavailable"
  });
});

test("selecting another map POI updates the shared details panel state", () => {
  const state = createPlaceDetailsState();
  const first = { name: "Shop One", latitude: 28.6, longitude: 77.2, source: "Geoapify" };
  const second = { name: "Shop Two", latitude: 28.61, longitude: 77.21, source: "Geoapify" };
  assert.equal(state.open(first), true);
  assert.equal(state.isOpen(), true);
  assert.equal(state.getSelected(), first);
  assert.match(state.getPhotoMessage(), /Geoapify nearby search/);
  assert.equal(state.open(second), true);
  assert.equal(state.getSelected(), second);
  assert.equal(state.getDetailsSource(), "Geoapify nearby search");
});

test("closing details does not clear route endpoints or selected place", () => {
  const endpoints = {
    origin: { latitude: 28.6, longitude: 77.2 },
    destination: { latitude: 28.62, longitude: 77.22 }
  };
  const before = structuredClone(endpoints);
  const state = createPlaceDetailsState(() => {
    endpoints.destination = null;
  });
  state.open({ name: "Hospital", latitude: 28.61, longitude: 77.21, source: "Geoapify" });
  state.close();
  assert.equal(state.isOpen(), false);
  assert.ok(state.getSelected());
  assert.deepEqual(endpoints, before);
});

test("Photon photos retain their unavailable state and Directions uses the existing callback", () => {
  let routeTarget = null;
  const state = createPlaceDetailsState((target) => { routeTarget = target; });
  const photonPlace = {
    name: "India Gate", display_name: "Rajpath, New Delhi", latitude: 28.6129, longitude: 77.2295
  };
  state.open(photonPlace);
  assert.match(state.getPhotoMessage(), /Photos unavailable from Photon place search/);
  assert.deepEqual(state.directions(), {
    name: "India Gate", displayName: "Rajpath, New Delhi", latitude: 28.6129, longitude: 77.2295
  });
  assert.deepEqual(routeTarget, state.getDirectionsTarget());
});


test("Geoapify Directions forwards its destination without replacing the origin", () => {
  const endpoints = {
    origin: { latitude: 28.57, longitude: 77.21 },
    destination: { latitude: 28.62, longitude: 77.22 }
  };
  const originBefore = structuredClone(endpoints.origin);
  const state = createPlaceDetailsState((target) => { endpoints.destination = target; });
  state.open({
    name: "Nearby Hospital", display_name: "Delhi", latitude: 28.58, longitude: 77.23,
    source: "Geoapify", category_label: "Hospitals"
  });
  state.directions();
  assert.deepEqual(endpoints.origin, originBefore);
  assert.deepEqual(endpoints.destination, {
    latitude: 28.58, longitude: 77.23, name: "Nearby Hospital", displayName: "Delhi"
  });
});
