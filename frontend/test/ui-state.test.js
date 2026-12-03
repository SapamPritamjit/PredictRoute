const assert = require("node:assert/strict");
const test = require("node:test");
const { createPlaceDetailsState, resolveMapLayer } = require("../ui-state.js");

test("map layer selection toggles between Street and configured Satellite", () => {
  assert.deepEqual(resolveMapLayer("street", true, "satellite"), { activeLayer: "street", message: "" });
  assert.deepEqual(resolveMapLayer("satellite", true, "street"), { activeLayer: "satellite", message: "" });
});

test("Satellite without an Esri key stays on Street with configuration guidance", () => {
  const result = resolveMapLayer("satellite", false, "street");
  assert.equal(result.activeLayer, "street");
  assert.match(result.message, /restricted public Esri API key/);
});

test("opening selects a POI and closing hides details without clearing the selection", () => {
  const state = createPlaceDetailsState();
  const first = { name: "India Gate", latitude: 28.6129, longitude: 77.2295 };
  const second = { name: "AIIMS", latitude: 28.5672, longitude: 77.21 };
  assert.equal(state.open(first), true);
  assert.equal(state.isOpen(), true);
  assert.equal(state.getSelected(), first);
  assert.equal(state.open(second), true);
  assert.equal(state.getSelected(), second);
  state.close();
  assert.equal(state.isOpen(), false);
  assert.equal(state.getSelected(), second);
});

test("missing photo data gets an explicit unavailable placeholder", () => {
  const state = createPlaceDetailsState();
  assert.equal(state.open({ name: "No photo", latitude: 1, longitude: 2 }), true);
  assert.match(state.getPhotoMessage(), /Photos unavailable/);
});

test("Directions passes selected Photon coordinates to the existing route callback", () => {
  let routeTarget = null;
  const state = createPlaceDetailsState((target) => { routeTarget = target; });
  state.open({ name: "India Gate", display_name: "Rajpath, New Delhi", latitude: 28.6129, longitude: 77.2295 });
  assert.deepEqual(state.directions(), { name: "India Gate", displayName: "Rajpath, New Delhi", latitude: 28.6129, longitude: 77.2295 });
  assert.deepEqual(routeTarget, state.getDirectionsTarget());
});
