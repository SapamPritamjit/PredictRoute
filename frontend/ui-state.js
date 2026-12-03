(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.PredictRouteUiState = api;
  }
}(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  var PHOTO_UNAVAILABLE = "Photos unavailable from Photon place search.";

  function resolveMapLayer(requested, hasApiKey, current) {
    if (requested !== "satellite") {
      return { activeLayer: "street", message: "" };
    }
    if (!hasApiKey) {
      return {
        activeLayer: current === "satellite" ? "street" : (current || "street"),
        message: "Satellite imagery needs a restricted public Esri API key. Configure frontend/runtime-config.js; Street remains available."
      };
    }
    return { activeLayer: "satellite", message: "" };
  }

  function createPlaceDetailsState(onDirections) {
    var selected = null;
    var open = false;

    function directionsTarget() {
      if (!selected || !Number.isFinite(selected.latitude) || !Number.isFinite(selected.longitude)) {
        return null;
      }
      return {
        latitude: selected.latitude,
        longitude: selected.longitude,
        name: selected.name || "Unnamed",
        displayName: selected.display_name || ""
      };
    }

    return {
      open: function (place) {
        if (!place || !Number.isFinite(place.latitude) || !Number.isFinite(place.longitude)) {
          return false;
        }
        selected = place;
        open = true;
        return true;
      },
      close: function () {
        open = false;
      },
      isOpen: function () {
        return open;
      },
      getSelected: function () {
        return selected;
      },
      getPhotoMessage: function () {
        return PHOTO_UNAVAILABLE;
      },
      getDirectionsTarget: directionsTarget,
      directions: function () {
        var target = directionsTarget();
        if (!target) return false;
        if (typeof onDirections === "function") onDirections(target);
        return target;
      }
    };
  }

  return {
    resolveMapLayer: resolveMapLayer,
    createPlaceDetailsState: createPlaceDetailsState
  };
}));
