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
  var GEOAPIFY_PHOTO_UNAVAILABLE = "Photos unavailable from Geoapify nearby search.";
  var POI_CATEGORY_LABELS = Object.freeze({
    shops: "Shops",
    hospitals: "Hospitals",
    markets: "Markets",
    parking: "Parking"
  });

  function toIstDateTimeLocal(date) {
    if (!(date instanceof Date) || !Number.isFinite(date.getTime())) {
      throw new TypeError("A valid Date is required");
    }
    var parts = new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Kolkata",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      hourCycle: "h23"
    }).formatToParts(date).reduce(function (values, part) {
      if (part.type !== "literal") values[part.type] = part.value;
      return values;
    }, {});
    return parts.year + "-" + parts.month + "-" + parts.day + "T" + parts.hour + ":00";
  }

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
        return selected && selected.source === "Geoapify"
          ? GEOAPIFY_PHOTO_UNAVAILABLE
          : PHOTO_UNAVAILABLE;
      },
      getDetailsSource: function () {
        return selected && selected.source === "Geoapify"
          ? "Geoapify nearby search"
          : "Photon place search";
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

  function describeRouteTraffic(routeOption, legacyData) {
    var source = routeOption && routeOption.traffic_source;
    var percent = routeOption && routeOption.traffic_coverage_percent;
    if (typeof source !== "string" || !source) {
      source = legacyData && legacyData.trafficSource;
    }
    if (typeof percent !== "number" || !Number.isFinite(percent)) {
      percent = legacyData && legacyData.trafficCoveragePercent;
    }

    var badge = source === "tomtom_live"
      ? { className: "nav-traffic-live", label: "Live traffic data" }
      : source === "mixed"
        ? { className: "nav-traffic-mixed", label: "Mixed live and historical traffic data" }
        : { className: "nav-traffic-historical", label: "Historical traffic data" };
    if (typeof percent === "number" && Number.isFinite(percent)) {
      badge.label += " — " + Math.round(percent) + "% route coverage";
    }
    return badge;
  }

  function describeConnectorExclusion(routeOption, legacyData) {
    if ((routeOption && routeOption.eta_includes_connectors === true) ||
        (legacyData && legacyData.eta_includes_connectors === true)) return "";

    var originDistance = routeOption && Number.isFinite(routeOption.origin_connector_distance_m)
      ? routeOption.origin_connector_distance_m
      : legacyData && Number.isFinite(legacyData.origin_connector_distance_m)
        ? legacyData.origin_connector_distance_m : 0;
    var destinationDistance = routeOption && Number.isFinite(routeOption.destination_connector_distance_m)
      ? routeOption.destination_connector_distance_m
      : legacyData && Number.isFinite(legacyData.destination_connector_distance_m)
        ? legacyData.destination_connector_distance_m : 0;
    var total = Math.max(0, originDistance) + Math.max(0, destinationDistance);
    if (total === 0) return "";

    var distance = total < 1 ? "<1" : String(Math.round(total));
    return "Distance and ETA exclude " + distance +
      " m of straight-line endpoint connectors shown on the map.";
  }

  function createAutocompleteRequestState() {
    var generation = 0;
    var activeQuery = "";

    return {
      updateQuery: function (query) {
        activeQuery = typeof query === "string" ? query.trim() : "";
        generation += 1;
        return generation;
      },
      beginRequest: function (query, requestGeneration) {
        var normalizedQuery = typeof query === "string" ? query.trim() : "";
        if (requestGeneration !== generation || normalizedQuery !== activeQuery) return null;
        return { generation: generation, query: activeQuery };
      },
      isCurrent: function (request, inputValue) {
        var currentInput = typeof inputValue === "string" ? inputValue.trim() : "";
        return !!request && request.generation === generation &&
          request.query === activeQuery && request.query === currentInput;
      }
    };
  }

  function buildRouteRequestPayload(origin, destination, departureDatetime) {
    return {
      origin_lat: origin.lat,
      origin_lon: origin.lon,
      dest_lat: destination.lat,
      dest_lon: destination.lon,
      departure_datetime: departureDatetime
    };
  }

  function describeRouteSource(httpStatus, body) {
    if (httpStatus !== 200 || !body || body.status !== "success") return null;
    return { kind: "api", label: "API route" };
  }

  function describeSnapFailure(detail) {
    if (typeof detail !== "string" || detail.indexOf("nearest graph node is") === -1) {
      return null;
    }

    var distance = detail.match(/nearest graph node is ([\d.]+) m away/i);
    var radius = detail.match(/exceeds the ([\d.]+) m snap radius/i);
    var distanceNote = distance && radius
      ? " The nearest mapped road node is approximately " + distance[1] +
        " m away; the supported limit is " + radius[1] + " m."
      : "";
    return "That selected place is not close enough to a supported road." +
      distanceNote +
      " Choose another autocomplete result, or select a location closer to a major mapped road.";
  }

  function createRouteRequestState() {
    var generation = 0;
    return {
      begin: function () {
        generation += 1;
        return generation;
      },
      invalidate: function () {
        generation += 1;
        return generation;
      },
      isCurrent: function (requestGeneration) {
        return requestGeneration === generation;
      }
    };
  }

  function createNearbyDiscoveryState() {
    var selectedCategory = null;
    var requestVersion = 0;

    return {
      selectCategory: function (category) {
        if (category !== null && !Object.prototype.hasOwnProperty.call(POI_CATEGORY_LABELS, category)) {
          return false;
        }
        selectedCategory = selectedCategory === category ? null : category;
        requestVersion += 1;
        return selectedCategory;
      },
      getCategory: function () {
        return selectedCategory;
      },
      getCategoryLabel: function (category) {
        return POI_CATEGORY_LABELS[category] || "Nearby places";
      },
      viewportRequest: function (bounds, zoom, minZoom) {
        if (!selectedCategory) return { state: "inactive" };
        if (!Number.isFinite(zoom) || zoom < minZoom) {
          return { state: "zoom", category: selectedCategory, minZoom: minZoom };
        }
        if (!bounds) return { state: "invalid" };
        var values = [bounds.west, bounds.south, bounds.east, bounds.north];
        if (!values.every(Number.isFinite) || bounds.west >= bounds.east || bounds.south >= bounds.north) {
          return { state: "invalid" };
        }
        return {
          state: "ready",
          category: selectedCategory,
          west: bounds.west,
          south: bounds.south,
          east: bounds.east,
          north: bounds.north
        };
      },
      beginRequest: function () {
        requestVersion += 1;
        return requestVersion;
      },
      cancelRequest: function () {
        requestVersion += 1;
      },
      isCurrentRequest: function (version) {
        return version === requestVersion;
      },
      describeResults: function (count) {
        if (!selectedCategory) return { state: "inactive", message: "" };
        if (count === 0) {
          return {
            state: "empty",
            message: "No nearby " + selectedCategory + " found in this viewport."
          };
        }
        return { state: "results", message: count + " nearby place" + (count === 1 ? "" : "s") + " found." };
      },
      describeError: function (message) {
        return {
          state: "error",
          message: typeof message === "string" && message ? message.slice(0, 300) : "Please try again."
        };
      }
    };
  }

  return {
    POI_CATEGORY_LABELS: POI_CATEGORY_LABELS,
    toIstDateTimeLocal: toIstDateTimeLocal,
    describeRouteTraffic: describeRouteTraffic,
    describeConnectorExclusion: describeConnectorExclusion,
    buildRouteRequestPayload: buildRouteRequestPayload,
    describeRouteSource: describeRouteSource,
    describeSnapFailure: describeSnapFailure,
    resolveMapLayer: resolveMapLayer,
    createPlaceDetailsState: createPlaceDetailsState,
    createAutocompleteRequestState: createAutocompleteRequestState,
    createRouteRequestState: createRouteRequestState,
    createNearbyDiscoveryState: createNearbyDiscoveryState
  };
}));
