/* PredictRoute frontend — two-view routing UX */

(function () {
  "use strict";

  var UiState = window.PredictRouteUiState;

  // ── Leaflet marker icon helper ─────────────────────────────
  function makeIcon(color) {
    var size = 28;
    var html = '<div style="width:' + size + 'px;height:' + size + 'px;">' +
      '<svg viewBox="0 0 24 24" width="' + size + '" height="' + size + '" xmlns="http://www.w3.org/2000/svg">' +
      '<path d="M12 2C8.13 2 5 5.13 5 9c0 5.25 7 13 7 13s7-7.75 7-13c0-3.87-3.13-7-7-7z" fill="' + color + '"/>' +
      '<circle cx="12" cy="9" r="2.5" fill="white"/></svg></div>';
    return L.divIcon({
      html: html,
      className: 'route-marker',
      iconSize: [size, size],
      iconAnchor: [size / 2, size],
      popupAnchor: [0, -size + 2]
    });
  }

  var ORIGIN_ICON = makeIcon('#16a34a');
  var DEST_ICON = makeIcon('#dc2626');

  // ── DOM refs ─────────────────────────────────────────────────
  var $ = function (sel) { return document.querySelector(sel); };

  // Planning view
  var planningView = $("#planning-view");
  var btnLocation = $("#btn-location");
  var btnDemo = $("#btn-demo");
  var originStatus = $("#origin-status");
  var originHint = $("#origin-hint");
  var searchInput = $("#search-input");
  var searchSpinner = $("#search-spinner");
  var resultsList = $("#results-list");
  var destStatus = $("#dest-status");
  var summaryOrigin = $("#summary-origin");
  var summaryDest = $("#summary-dest");
  var datetimeInput = $("#datetime-input");
  var btnRoute = $("#btn-route");
  var routeStatus = $("#route-status");

  // Navigation view
  var navigationView = $("#navigation-view");
  var btnBack = $("#btn-back");
  var navBottomCard = $("#nav-bottom-card");
  var gpsStatusEl = $("#gps-status");
  var mapLayerMessage = $("#map-layer-message");
  var mapLayerStreetButton = $("#map-layer-street");
  var mapLayerSatelliteButton = $("#map-layer-satellite");
  var placeDetailsPanel = $("#place-details-panel");
  var placeDetailsContent = $("#place-details-content");
  var closePlaceDetailsButton = $("#close-place-details");
  var placeDetailsDirectionsButton = $("#place-details-directions");
  var poiDiscoveryStatus = $("#poi-discovery-status");
  var poiCategoryButtons = document.querySelectorAll("[data-poi-category]");

  // ── Leaflet nav map (deferred init) ──────────────────────────
  var navMap = null;
  var navRouteLayer = null;
  var navPoiLayer = null;
  var navMapInitialized = false;
  var streetTileLayer = null;
  var satelliteTileLayer = null;
  var satelliteTilesLoaded = false;
  var activeMapLayer = "street";
  var esriApiKey = window.PREDICTROUTE_CONFIG && typeof window.PREDICTROUTE_CONFIG.arcgisApiKey === "string"
    ? window.PREDICTROUTE_CONFIG.arcgisApiKey.trim()
    : "";

  function updateMapLayerControls(message) {
    if (mapLayerStreetButton) {
      mapLayerStreetButton.classList.toggle("is-active", activeMapLayer === "street");
      mapLayerStreetButton.setAttribute("aria-pressed", activeMapLayer === "street" ? "true" : "false");
    }
    if (mapLayerSatelliteButton) {
      mapLayerSatelliteButton.classList.toggle("is-active", activeMapLayer === "satellite");
      mapLayerSatelliteButton.setAttribute("aria-pressed", activeMapLayer === "satellite" ? "true" : "false");
    }
    if (mapLayerMessage) {
      if (message) {
        mapLayerMessage.textContent = message;
        mapLayerMessage.classList.remove("hidden");
      } else {
        mapLayerMessage.textContent = "";
        mapLayerMessage.classList.add("hidden");
      }
    }
  }

  function fallBackToStreet(message) {
    if (satelliteTileLayer && navMap && navMap.hasLayer(satelliteTileLayer)) {
      navMap.removeLayer(satelliteTileLayer);
    }
    satelliteTileLayer = null;
    satelliteTilesLoaded = false;
    if (streetTileLayer && navMap && !navMap.hasLayer(streetTileLayer)) {
      streetTileLayer.addTo(navMap);
    }
    activeMapLayer = "street";
    updateMapLayerControls(message);
  }

  function selectMapLayer(requested) {
    var result = UiState.resolveMapLayer(requested, Boolean(esriApiKey), activeMapLayer);
    if (result.message) {
      activeMapLayer = result.activeLayer;
      updateMapLayerControls(result.message);
      return;
    }

    if (requested !== "satellite") {
      if (satelliteTileLayer && navMap.hasLayer(satelliteTileLayer)) {
        navMap.removeLayer(satelliteTileLayer);
      }
      if (streetTileLayer && !navMap.hasLayer(streetTileLayer)) {
        streetTileLayer.addTo(navMap);
      }
      activeMapLayer = "street";
      updateMapLayerControls("");
      return;
    }

    if (!window.L.esri || !window.L.esri.Vector || typeof window.L.esri.Vector.vectorBasemapLayer !== "function") {
      fallBackToStreet("Satellite imagery could not load because the Esri Leaflet Vector plugin is unavailable. Street remains active.");
      return;
    }

    activeMapLayer = "satellite";
    updateMapLayerControls("");
    if (!satelliteTileLayer) {
      satelliteTilesLoaded = false;
      satelliteTileLayer = L.esri.Vector.vectorBasemapLayer("arcgis/imagery", { token: esriApiKey });
      satelliteTileLayer.on("load", function () {
        satelliteTilesLoaded = true;
        if (activeMapLayer === "satellite" && streetTileLayer && navMap.hasLayer(streetTileLayer)) {
          navMap.removeLayer(streetTileLayer);
        }
      });
      var handleSatelliteError = function () {
        if (activeMapLayer === "satellite" && !satelliteTilesLoaded) {
          fallBackToStreet("Esri imagery was rejected or unavailable. Check the public key, referrer restrictions, and basemap privilege. Street remains active.");
        }
      };
      satelliteTileLayer.on("tileerror", handleSatelliteError);
      satelliteTileLayer.on("error", handleSatelliteError);
    }
    satelliteTileLayer.addTo(navMap);
  }

  function initNavMap() {
    if (navMapInitialized) {
      navMap.invalidateSize();
      return;
    }
    navMap = L.map("nav-map", {
      zoomControl: true,
      attributionControl: true
    }).setView([28.6139, 77.2090], 12);
    streetTileLayer = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; <a href=\"https://www.openstreetmap.org/copyright\">OpenStreetMap</a>",
      maxZoom: 19
    }).addTo(navMap);
    activeMapLayer = "street";
    updateMapLayerControls("");
    navPoiLayer = L.layerGroup().addTo(navMap);
    navRouteLayer = L.layerGroup().addTo(navMap);
    navMap.on("dragstart", function () { gpsFollowing = false; });
    navMap.on("moveend", function () {
      if (poiDiscovery && poiDiscovery.getCategory()) scheduleNearbyDiscovery();
    });
    navMapInitialized = true;
  }

  mapLayerStreetButton.addEventListener("click", function () { selectMapLayer("street"); });
  mapLayerSatelliteButton.addEventListener("click", function () { selectMapLayer("satellite"); });

  // ── State ────────────────────────────────────────────────────
  var origin = null;
  var originType = null;
  var destination = null;
  var searchTimeout = null;
  var searchController = null;
  var autocompleteRequestState = UiState.createAutocompleteRequestState();
  var lastRouteData = null;
  var lastRouteSource = null;
  var routeRequestState = UiState.createRouteRequestState();
  var destinationPlace = null;
  var placeDetails = UiState.createPlaceDetailsState(handlePlaceDirections);
  var poiDiscovery = UiState.createNearbyDiscoveryState();
  var poiRequestTimer = null;
  var poiRequestController = null;
  var poiResultCache = Object.create(null);
  var POI_MIN_ZOOM = 12;
  var POI_DEBOUNCE_MS = 450;
  var POI_CACHE_TTL_MS = 60000;
  var POI_CACHE_MAX_ENTRIES = 12;

  // ── Route comparison state ───────────────────────────────────
  var navRouteOptions = [];
  var selectedRouteId = null;
  var navRoutePolylines = {};
  var navLegacyFallback = false;
  var navDetailsOpen = false;

  var REPLAY_START = "2024-08-11";

  // ── GPS live tracking state ──────────────────────────────────
  var gpsWatchId = null;
  var userPositionMarker = null;
  var accuracyCircle = null;
  var gpsFollowing = true;
  var lastGpsPosition = null;

  // ── Blue user-position marker + accuracy circle ──────────────
  function createOrUpdateUserMarker(lat, lng, accuracy) {
    if (!navMap) return;

    if (!userPositionMarker) {
      userPositionMarker = L.circleMarker([lat, lng], {
        radius: 8,
        color: '#ffffff',
        weight: 3,
        fillColor: '#2563eb',
        fillOpacity: 1
      }).addTo(navMap);
      userPositionMarker.bindPopup('<div class="popup-label">Your location</div>');
    } else {
      userPositionMarker.setLatLng([lat, lng]);
    }

    if (typeof accuracy === "number" && accuracy > 0 && accuracy < 1000) {
      if (!accuracyCircle) {
        accuracyCircle = L.circle([lat, lng], {
          radius: accuracy,
          color: '#2563eb',
          weight: 1,
          fillColor: '#2563eb',
          fillOpacity: 0.08,
          opacity: 0.3
        }).addTo(navMap);
      } else {
        accuracyCircle.setLatLng([lat, lng]);
        accuracyCircle.setRadius(accuracy);
      }
    }
  }

  function removeUserMarker() {
    if (userPositionMarker && navMap) {
      navMap.removeLayer(userPositionMarker);
      userPositionMarker = null;
    }
    if (accuracyCircle && navMap) {
      navMap.removeLayer(accuracyCircle);
      accuracyCircle = null;
    }
  }

  // ── GPS live tracking start / stop ───────────────────────────
  function startGpsTracking() {
    if (!navigator.geolocation) return;
    stopGpsTracking();
    gpsFollowing = true;

    if (gpsStatusEl) {
      gpsStatusEl.textContent = "Updating your location\u2026";
      gpsStatusEl.className = "gps-status gps-active";
    }

    gpsWatchId = navigator.geolocation.watchPosition(
      function (pos) {
        var lat = pos.coords.latitude;
        var lng = pos.coords.longitude;
        var accuracy = pos.coords.accuracy;

        lastGpsPosition = { lat: lat, lng: lng, accuracy: accuracy };

        if (navMap) {
          createOrUpdateUserMarker(lat, lng, accuracy);

          if (gpsFollowing) {
            navMap.panTo([lat, lng], { animate: true, duration: 0.5 });
          }
        }

        if (gpsStatusEl) {
          gpsStatusEl.textContent = "Live location active";
          gpsStatusEl.className = "gps-status gps-active";
        }
      },
      function (err) {
        if (gpsStatusEl) {
          gpsStatusEl.textContent = "Live location unavailable";
          gpsStatusEl.className = "gps-status gps-error";
        }
      },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 5000 }
    );
  }

  function stopGpsTracking() {
    if (gpsWatchId !== null) {
      navigator.geolocation.clearWatch(gpsWatchId);
      gpsWatchId = null;
    }
    removeUserMarker();
    gpsFollowing = true;
    lastGpsPosition = null;
    if (gpsStatusEl) {
      gpsStatusEl.className = "gps-status hidden";
    }
  }

  // ── View switching ───────────────────────────────────────────
  function showNavigation() {
    planningView.classList.add("hidden");
    navigationView.classList.remove("hidden");
    initNavMap();
    setTimeout(function () {
      if (navMap) navMap.invalidateSize();
      if (poiDiscovery && poiDiscovery.getCategory()) scheduleNearbyDiscovery();
    }, 100);
  }

  function showPlanning() {
    if (poiDiscovery) stopPoiRequest();
    navigationView.classList.add("hidden");
    planningView.classList.remove("hidden");
  }

  // ── Init departure to the current IST hour ─────────────────────
  function initDatetime() {
    var istDateTime = UiState.toIstDateTimeLocal(new Date());
    datetimeInput.value = istDateTime.slice(0, 10) < REPLAY_START
      ? REPLAY_START + "T08:00"
      : istDateTime;
  }
  initDatetime();
  datetimeInput.addEventListener("input", function () {
    invalidateRoute();
  });

  // ── Helpers ──────────────────────────────────────────────────
  function showStatus(el, msg, type) {
    el.textContent = msg;
    el.className = "status " + type;
  }
  function hideStatus(el) { el.className = "status hidden"; }
  function escHtml(s) {
    var d = document.createElement("div");
    d.appendChild(document.createTextNode(s));
    return d.innerHTML;
  }

  function setOrigin(lat, lon, label, type) {
    if (!origin || origin.lat !== lat || origin.lon !== lon) invalidateRoute();
    origin = { lat: lat, lon: lon, label: label };
    originType = type || "REAL";
    var display = label;
    if (type === "DEMO") {
      display += ' <span class="demo-badge">DEMO</span>';
    }
    summaryOrigin.innerHTML = display;
    btnRoute.disabled = !(origin && destination);
  }

  function invalidateRoute() {
    routeRequestState.invalidate();
    lastRouteData = null;
    lastRouteSource = null;
    navRouteOptions = [];
    selectedRouteId = null;
    navRoutePolylines = {};
    if (navRouteLayer) clearNavMap();
    if (navBottomCard) navBottomCard.innerHTML = "";
    if (btnRoute) {
      btnRoute.disabled = !(origin && destination);
      btnRoute.textContent = "Find Route";
    }
    if (routeStatus) hideStatus(routeStatus);
  }

  function setDestination(lat, lon, label, displayName, place) {
    if (!destination || destination.lat !== lat || destination.lon !== lon) invalidateRoute();
    destination = { lat: lat, lon: lon, label: label, displayName: displayName };
    destinationPlace = place || null;
    summaryDest.textContent = label;
    btnRoute.disabled = !(origin && destination);
  }

  function placeDetailField(label, value) {
    return "<div class=\"place-details-field\"><span class=\"place-details-label\">" +
      escHtml(label) + "</span><div class=\"place-details-value\">" + escHtml(value) + "</div></div>";
  }

  function openPlaceDetails(place) {
    if (!placeDetails.open(place)) return;
    var photoMessage = placeDetails.getPhotoMessage();
    var category = place.category_label || place.place_type || place.category || "";
    var coordinates = Number(place.latitude).toFixed(6) + ", " + Number(place.longitude).toFixed(6);
    var html = "<div class=\"place-photo-placeholder\" role=\"img\" aria-label=\"" +
      escHtml(photoMessage) + "\">" + escHtml(photoMessage) + "</div>";
    html += "<div class=\"place-details-name\">" + escHtml(place.name || "Unnamed") + "</div>";
    if (category) {
      html += "<div class=\"place-details-category\">" + escHtml(category) + "</div>";
    }
    html += "<div class=\"place-details-fields\">";
    if (place.display_name) html += placeDetailField("Address / location", place.display_name);
    html += placeDetailField("Coordinates", coordinates);
    if (place.phone) html += placeDetailField("Phone", place.phone);
    if (place.website) html += placeDetailField("Website", place.website);
    if (place.opening_hours) html += placeDetailField("Opening hours", place.opening_hours);
    if (place.osm_type) html += placeDetailField("OpenStreetMap object type", place.osm_type);
    html += "</div><p class=\"place-details-source\">Place details are limited to fields returned by " +
      escHtml(placeDetails.getDetailsSource()) + ".</p>";
    placeDetailsContent.innerHTML = html;
    placeDetailsPanel.classList.remove("hidden");
  }

  function showPlacePreview(place) {
    if (!place || !navMap || lastRouteData) return;
    if (navRouteLayer) navRouteLayer.clearLayers();
    navRoutePolylines = {};
    navRouteOptions = [];
    selectedRouteId = null;
    var marker = L.marker([place.latitude, place.longitude], { icon: DEST_ICON, zIndexOffset: 1000 }).addTo(navRouteLayer);
    marker.on("click", function () { openPlaceDetails(place); });
    navMap.setView([place.latitude, place.longitude], 15);
    navBottomCard.innerHTML = "<div class=\"nav-place-hint\">Choose Directions to plan a route to this place.</div>";
    setTimeout(function () { if (navMap) navMap.invalidateSize(); }, 150);
  }

  function handlePlaceDirections(target) {
    if (!target) return;
    setDestination(target.latitude, target.longitude, target.name, target.displayName, placeDetails.getSelected());
    if (!origin) {
      showPlanning();
      showStatus(originStatus, "Set an origin before requesting directions. Your selected place remains the destination.", "info");
      return;
    }
    showPlanning();
    btnRoute.click();
  }

  closePlaceDetailsButton.addEventListener("click", function () {
    placeDetails.close();
    placeDetailsPanel.classList.add("hidden");
  });
  placeDetailsDirectionsButton.addEventListener("click", function () {
    placeDetails.directions();
  });

  function setPoiDiscoveryStatus(message, state) {
    if (!poiDiscoveryStatus) return;
    poiDiscoveryStatus.textContent = message;
    poiDiscoveryStatus.classList.toggle("is-error", state === "error");
    poiDiscoveryStatus.classList.toggle("is-loading", state === "loading");
  }

  function updatePoiCategoryButtons() {
    var selected = poiDiscovery.getCategory();
    Array.prototype.forEach.call(poiCategoryButtons, function (button) {
      var active = button.getAttribute("data-poi-category") === selected;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  function stopPoiRequest() {
    if (poiRequestTimer !== null) {
      clearTimeout(poiRequestTimer);
      poiRequestTimer = null;
    }
    if (poiRequestController) {
      poiRequestController.abort();
      poiRequestController = null;
    }
    poiDiscovery.cancelRequest();
  }

  function selectPoiCategory(button) {
    var category = button.getAttribute("data-poi-category");
    if (poiDiscovery.selectCategory(category) === false) return;
    updatePoiCategoryButtons();
    if (navPoiLayer) navPoiLayer.clearLayers();
    scheduleNearbyDiscovery(0);
  }

  Array.prototype.forEach.call(poiCategoryButtons, function (button) {
    button.addEventListener("click", function () { selectPoiCategory(button); });
  });

  function scheduleNearbyDiscovery(delay) {
    stopPoiRequest();
    var category = poiDiscovery.getCategory();
    if (!category) {
      if (navPoiLayer) navPoiLayer.clearLayers();
      setPoiDiscoveryStatus("Choose a category to search this map area.", "idle");
      return;
    }
    if (!navMap || !navPoiLayer) return;

    navPoiLayer.clearLayers();
    var bounds = navMap.getBounds();
    var request = poiDiscovery.viewportRequest({
      west: bounds.getWest(), south: bounds.getSouth(),
      east: bounds.getEast(), north: bounds.getNorth()
    }, navMap.getZoom(), POI_MIN_ZOOM);
    if (request.state === "zoom") {
      setPoiDiscoveryStatus("Zoom in to level " + request.minZoom + " or closer to search nearby places.", "idle");
      return;
    }
    if (request.state !== "ready") {
      setPoiDiscoveryStatus("The visible map area could not be searched. Adjust the map and try again.", "error");
      return;
    }
    setPoiDiscoveryStatus("Searching " + poiDiscovery.getCategoryLabel(category).toLowerCase() + " in the visible map area…", "loading");
    poiRequestTimer = setTimeout(function () {
      poiRequestTimer = null;
      fetchNearbyPlaces(request);
    }, typeof delay === "number" ? delay : POI_DEBOUNCE_MS);
  }

  function poiViewportKey(request) {
    return [request.category, request.west, request.south, request.east, request.north]
      .map(function (value, index) { return index === 0 ? value : Number(value).toFixed(4); })
      .join("|");
  }

  function fetchNearbyPlaces(request) {
    var key = poiViewportKey(request);
    var version = poiDiscovery.beginRequest();
    var cached = poiResultCache[key];
    if (cached && cached.expiresAt > Date.now()) {
      var count = renderPoiMarkers(cached.results);
      var status = poiDiscovery.describeResults(count);
      setPoiDiscoveryStatus(status.message, status.state);
      return;
    }
    if (cached) delete poiResultCache[key];
    var params = new URLSearchParams({
      category: request.category,
      west: request.west.toFixed(4), south: request.south.toFixed(4),
      east: request.east.toFixed(4), north: request.north.toFixed(4), limit: "60"
    });
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    poiRequestController = controller;
    var options = controller ? { signal: controller.signal } : {};
    fetch("/api/nearby?" + params.toString(), options)
      .then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) {
          if (!response.ok) throw new Error(body.detail || "Server returned " + response.status);
          return body;
        });
      })
      .then(function (data) {
        if (!poiDiscovery.isCurrentRequest(version)) return;
        if (!Array.isArray(data.results)) throw new Error("Nearby search returned an invalid response.");
        poiResultCache[key] = { results: data.results, expiresAt: Date.now() + POI_CACHE_TTL_MS };
        var keys = Object.keys(poiResultCache);
        while (keys.length > POI_CACHE_MAX_ENTRIES) delete poiResultCache[keys.shift()];
        var count = renderPoiMarkers(data.results);
        var status = poiDiscovery.describeResults(count);
        setPoiDiscoveryStatus(status.message, status.state);
      })
      .catch(function (error) {
        if (error && error.name === "AbortError") return;
        if (!poiDiscovery.isCurrentRequest(version)) return;
        if (navPoiLayer) navPoiLayer.clearLayers();
        var failure = poiDiscovery.describeError(error.message);
        setPoiDiscoveryStatus("Nearby search failed: " + failure.message, failure.state);
      })
      .then(function () {
        if (poiRequestController === controller) poiRequestController = null;
      });
  }

  function poiMarkerIcon(category) {
    var colors = { shops: "#7c3aed", hospitals: "#dc2626", markets: "#ea580c", parking: "#0284c7" };
    return makeIcon(colors[category] || "#475569");
  }

  function makePoiClusterIcon(count) {
    return L.divIcon({
      html: '<span class="poi-cluster-bubble" aria-label="' + count + ' nearby places">' + count + "</span>",
      className: "poi-cluster-marker",
      iconSize: [36, 36],
      iconAnchor: [18, 18]
    });
  }

  function renderPoiMarkers(results) {
    if (!navPoiLayer || !navMap) return 0;
    navPoiLayer.clearLayers();
    var unique = [];
    var seen = Object.create(null);
    results.forEach(function (place) {
      if (!place || typeof place.id !== "string" || !place.id || seen[place.id] ||
          typeof place.name !== "string" || !place.name.trim() ||
          !Number.isFinite(place.latitude) || !Number.isFinite(place.longitude) ||
          place.latitude < -90 || place.latitude > 90 || place.longitude < -180 || place.longitude > 180) return;
      seen[place.id] = true;
      unique.push(place);
    });

    var clusters = [];
    unique.forEach(function (place) {
      var point = navMap.latLngToContainerPoint([place.latitude, place.longitude]);
      var cluster = null;
      for (var i = 0; i < clusters.length; i++) {
        var dx = clusters[i].x - point.x;
        var dy = clusters[i].y - point.y;
        if (dx * dx + dy * dy <= 44 * 44) { cluster = clusters[i]; break; }
      }
      if (!cluster) {
        cluster = { x: point.x, y: point.y, places: [] };
        clusters.push(cluster);
      }
      cluster.places.push(place);
      cluster.x = cluster.places.reduce(function (sum, item) {
        return sum + navMap.latLngToContainerPoint([item.latitude, item.longitude]).x;
      }, 0) / cluster.places.length;
      cluster.y = cluster.places.reduce(function (sum, item) {
        return sum + navMap.latLngToContainerPoint([item.latitude, item.longitude]).y;
      }, 0) / cluster.places.length;
    });

    clusters.forEach(function (cluster) {
      if (cluster.places.length === 1) {
        var place = cluster.places[0];
        L.marker([place.latitude, place.longitude], { icon: poiMarkerIcon(place.category) })
          .addTo(navPoiLayer)
          .on("click", function () { openPlaceDetails(place); });
        return;
      }
      var center = [
        cluster.places.reduce(function (sum, place) { return sum + place.latitude; }, 0) / cluster.places.length,
        cluster.places.reduce(function (sum, place) { return sum + place.longitude; }, 0) / cluster.places.length
      ];
      L.marker(center, { icon: makePoiClusterIcon(cluster.places.length), keyboard: true })
        .addTo(navPoiLayer)
        .on("click", function () {
          navMap.setView(center, Math.min(18, Math.max(navMap.getZoom() + 2, 14)));
        });
    });
    return unique.length;
  }

  // ── Draw routes on nav map ───────────────────────────────────
  function clearNavMap() {
    if (navRouteLayer) navRouteLayer.clearLayers();
  }

  var ROUTE_COLORS = {
    fastest: "#2563eb",
    shortest: "#f97316",
    least_congested: "#16a34a"
  };

  function routeColor(id) {
    return ROUTE_COLORS[id] || "#2563eb";
  }

  function formatDistance(km) {
    if (typeof km !== "number" || !isFinite(km)) return "\u2014";
    if (km < 1) return Math.round(km * 1000) + " m";
    return km.toFixed(2) + " km";
  }

  function formatEta(min) {
    if (typeof min !== "number" || !isFinite(min)) return "\u2014";
    if (min < 1) return "<1 min";
    return "~" + Math.round(min) + " min";
  }

  function formatRatio(value) {
    if (typeof value !== "number" || !isFinite(value)) return "\u2014";
    return value.toFixed(2);
  }

  function normalizeRouteOptions(data) {
    var opts = (data && Array.isArray(data.route_options)) ? data.route_options : [];

    if (opts.length > 0) {
      navLegacyFallback = false;
      return opts.map(function (o, i) {
        return {
          id: o.id || (i === 0 ? "fastest" : "option_" + i),
          label: o.label || (i === 0 ? "Fastest" : "Route " + (i + 1)),
          objective: o.objective || "",
          distance_km: typeof o.distance_km === "number" ? o.distance_km : 0,
          eta_minutes: typeof o.eta_minutes === "number" ? o.eta_minutes : 0,
          mean_ratio: typeof o.mean_ratio === "number" ? o.mean_ratio : 0,
          max_ratio: typeof o.max_ratio === "number" ? o.max_ratio : 0,
          search_time_seconds: typeof o.search_time_seconds === "number" ? o.search_time_seconds : 0,
          edge_count: typeof o.edge_count === "number" ? o.edge_count : (o.route ? o.route.length : 0),
          synthetic_reverse_edges: typeof o.synthetic_reverse_edges === "number" ? o.synthetic_reverse_edges : 0,
          warnings: Array.isArray(o.warnings) ? o.warnings : [],
          traffic_source: typeof o.traffic_source === "string" ? o.traffic_source : null,
          traffic_coverage_status: typeof o.traffic_coverage_status === "string" ? o.traffic_coverage_status : null,
          traffic_coverage_percent: typeof o.traffic_coverage_percent === "number" ? o.traffic_coverage_percent : null,
          traffic_segments_total: typeof o.traffic_segments_total === "number" ? o.traffic_segments_total : null,
          traffic_segments_with_live_overrides: typeof o.traffic_segments_with_live_overrides === "number" ? o.traffic_segments_with_live_overrides : null,
          historical_prediction_fallback_used: typeof o.historical_prediction_fallback_used === "boolean" ? o.historical_prediction_fallback_used : null,
          origin_connector_distance_m: typeof o.origin_connector_distance_m === "number" ? o.origin_connector_distance_m : null,
          destination_connector_distance_m: typeof o.destination_connector_distance_m === "number" ? o.destination_connector_distance_m : null,
          eta_includes_connectors: typeof o.eta_includes_connectors === "boolean" ? o.eta_includes_connectors : null,
          route: Array.isArray(o.route) ? o.route : [],
          route_coordinates: Array.isArray(o.route_coordinates) ? o.route_coordinates : []
        };
      });
    }

    // Backward compatibility: older API responses have no route_options.
    navLegacyFallback = true;
    return [{
      id: "fastest",
      label: "Fastest",
      objective: "predicted_travel_time",
      distance_km: typeof data.distance_km === "number" ? data.distance_km : 0,
      eta_minutes: typeof data.eta_minutes === "number" ? data.eta_minutes : 0,
      mean_ratio: typeof data.mean_ratio === "number" ? data.mean_ratio : 0,
      max_ratio: typeof data.max_ratio === "number" ? data.max_ratio : 0,
      search_time_seconds: typeof data.search_time_seconds === "number" ? data.search_time_seconds : 0,
      edge_count: data.route ? data.route.length : 0,
      synthetic_reverse_edges: typeof data.synthetic_reverse_edges === "number" ? data.synthetic_reverse_edges : 0,
      warnings: Array.isArray(data.warnings) ? data.warnings : [],
      traffic_source: typeof data.trafficSource === "string" ? data.trafficSource : "historical_fallback",
      traffic_coverage_status: typeof data.trafficCoverageStatus === "string" ? data.trafficCoverageStatus : null,
      traffic_coverage_percent: typeof data.trafficCoveragePercent === "number" ? data.trafficCoveragePercent : null,
      traffic_segments_total: typeof data.trafficRouteSegmentsTotal === "number" ? data.trafficRouteSegmentsTotal : null,
      traffic_segments_with_live_overrides: typeof data.trafficRouteSegmentsWithLiveOverrides === "number" ? data.trafficRouteSegmentsWithLiveOverrides : null,
      historical_prediction_fallback_used: typeof data.historicalPredictionFallbackUsed === "boolean" ? data.historicalPredictionFallbackUsed : null,
      origin_connector_distance_m: typeof data.origin_connector_distance_m === "number" ? data.origin_connector_distance_m : null,
      destination_connector_distance_m: typeof data.destination_connector_distance_m === "number" ? data.destination_connector_distance_m : null,
      eta_includes_connectors: typeof data.eta_includes_connectors === "boolean" ? data.eta_includes_connectors : null,
      route: Array.isArray(data.route) ? data.route : [],
      route_coordinates: Array.isArray(data.route_coordinates) ? data.route_coordinates : []
    }];
  }

  function selectedOption() {
    if (!navRouteOptions.length) return null;
    for (var i = 0; i < navRouteOptions.length; i++) {
      if (navRouteOptions[i].id === selectedRouteId) return navRouteOptions[i];
    }
    return navRouteOptions[0];
  }

  function applyRouteSelection() {
    Object.keys(navRoutePolylines).forEach(function (id) {
      var polyline = navRoutePolylines[id];
      if (!polyline) return;
      var isSelected = id === selectedRouteId;
      polyline.setStyle({
        weight: isSelected ? 6 : 3,
        opacity: isSelected ? 0.95 : 0.35
      });
      if (isSelected) polyline.bringToFront();
    });
  }

  function selectRoute(id) {
    if (!id) return;
    selectedRouteId = id;
    applyRouteSelection();
    if (lastRouteData) renderNavResult(lastRouteData);
  }

  function drawRouteOnNavMap(data) {
    initNavMap();
    clearNavMap();
    navRoutePolylines = {};

    navRouteOptions = normalizeRouteOptions(data);
    selectedRouteId = navRouteOptions.length ? navRouteOptions[0].id : null;

    var allBounds = L.latLngBounds([]);
    var hasRoute = false;

    navRouteOptions.forEach(function (option) {
      var coords = option.route_coordinates;
      if (!coords || coords.length < 2) return;

      var latlngs = coords.map(function (c) { return [c[0], c[1]]; });
      var polyline = L.polyline(latlngs, {
        color: routeColor(option.id),
        weight: 3,
        opacity: 0.35,
        lineJoin: 'round',
        lineCap: 'round'
      }).addTo(navRouteLayer);

      polyline.on("click", function () { selectRoute(option.id); });
      navRoutePolylines[option.id] = polyline;
      allBounds.extend(polyline.getBounds());
      hasRoute = true;
    });

    var oLat = data.origin.latitude, oLon = data.origin.longitude;
    var dLat = data.destination.actual_latitude || data.destination.latitude;
    var dLon = data.destination.actual_longitude || data.destination.longitude;

    var originName = origin ? origin.label : "Origin";
    var destName = destination ? destination.label : "Destination";

    L.marker([oLat, oLon], { icon: ORIGIN_ICON, zIndexOffset: 1000 })
      .bindPopup('<div class="popup-label">Origin</div><div class="popup-name">' + escHtml(originName) + '</div>')
      .addTo(navRouteLayer);

    var routeDestinationMarker = L.marker([dLat, dLon], { icon: DEST_ICON, zIndexOffset: 1000 })
      .bindPopup("<div class=\"popup-label\">Destination</div><div class=\"popup-name\">" + escHtml(destName) + "</div>")
      .addTo(navRouteLayer);
    routeDestinationMarker.on("click", function () {
      if (destinationPlace) openPlaceDetails(destinationPlace);
    });

    // Show blue user-position marker if GPS position is available
    if (lastGpsPosition && originType === "REAL") {
      createOrUpdateUserMarker(lastGpsPosition.lat, lastGpsPosition.lng, lastGpsPosition.accuracy);
    }

    if (hasRoute && allBounds.isValid()) {
      var isMobile = window.innerWidth <= 600;
      var padVert = isMobile ? 60 : 80;
      var padHoriz = isMobile ? 30 : 50;
      navMap.fitBounds(allBounds, { padding: [padVert, padHoriz], maxZoom: 16 });
    }

    setTimeout(function () { if (navMap) navMap.invalidateSize(); }, 150);
    applyRouteSelection();
  }

  // ── Render route summary into nav bottom card ────────────────
  function renderNavResult(data) {
    if (lastRouteSource !== "API route") return;
    var options = navRouteOptions.length ? navRouteOptions : normalizeRouteOptions(data);
    if (!navRouteOptions.length) navRouteOptions = options;

    var selected = selectedOption() || options[0];
    var originLabel = origin ? origin.label : "Origin";
    var destLabel = destination ? destination.label : "Destination";

    var h = "";
    h += '<div class="nav-route-found">Route found</div>';
    h += '<div class="nav-route-source">' + escHtml(lastRouteSource) + '</div>';

    // Traffic source and coverage follow the selected route option.
    var trafficBadge = UiState.describeRouteTraffic(selected, data);
    h += '<div class="nav-traffic-badge ' + trafficBadge.className + '">' +
      escHtml(trafficBadge.label) + '</div>';

    // Route comparison cards (hidden for legacy single-route responses)
    if (!navLegacyFallback && options.length > 0) {
      h += '<div class="nav-options" role="list" style="grid-template-columns:repeat(' + options.length + ',1fr)">';
      options.forEach(function (opt, idx) {
        var isSel = selected && opt.id === selected.id;
        var color = routeColor(opt.id);
        h += '<button type="button" class="nav-option' + (isSel ? ' is-selected' : '') + '"';
        h += ' style="--route-color:' + color + '"';
        h += ' data-action="select-route" data-route-index="' + idx + '"';
        h += ' aria-pressed="' + (isSel ? 'true' : 'false') + '">';
        h += '<span class="nav-option-swatch" style="background:' + color + '"></span>';
        h += '<span class="nav-option-label">' + escHtml(opt.label) + '</span>';
        h += '<span class="nav-option-metric">' + formatEta(opt.eta_minutes) + '</span>';
        h += '<span class="nav-option-sub">' + formatDistance(opt.distance_km) + '</span>';
        h += '<span class="nav-option-ratio">Mean ratio ' + formatRatio(opt.mean_ratio) + '</span>';
        h += '</button>';
      });
      h += '</div>';
    }

    h += '<div class="nav-endpoints">';
    h += '<div class="nav-ep"><span class="marker-dot" style="background:#16a34a"></span><span class="ep-name">' + escHtml(originLabel) + '</span></div>';
    h += '<div class="nav-connector"></div>';
    h += '<div class="nav-ep"><span class="marker-dot" style="background:#dc2626"></span><span class="ep-name">' + escHtml(destLabel) + '</span></div>';
    h += '</div>';
    h += '<div class="nav-metrics">';
    h += '<div><div class="metric-val">' + formatDistance(selected.distance_km) + '</div><div class="metric-lbl">Distance</div></div>';
    h += '<div><div class="metric-val">' + formatEta(selected.eta_minutes) + '</div><div class="metric-lbl">Estimated time</div></div>';
    h += '</div>';
    var connectorNote = UiState.describeConnectorExclusion(selected, data);
    if (connectorNote) {
      h += '<p class="nav-connector-note">' + escHtml(connectorNote) + '</p>';
    }

    // Collapsible technical details
    h += '<button class="nav-details-toggle' + (navDetailsOpen ? ' open' : '') + '" data-action="toggle-nav-details">';
    h += '<span>Route details</span><span class="toggle-arrow">&#9660;</span>';
    h += '</button>';
    h += '<div class="nav-details-body' + (navDetailsOpen ? ' open' : '') + '" id="nav-details-body">';
    h += '<div class="nav-details-body-inner">';
    if (!navLegacyFallback) {
      h += navDetailMetric("Selected route", selected.label);
    }
    h += navDetailMetric("Origin type", originType === "DEMO" ? "DEMO (test coordinate)" : "REAL (browser GPS)");
    h += navDetailMetric("Origin snap", (data.origin_snap_distance_m || 0).toFixed(0) + " m");
    h += navDetailMetric("Destination snap", (data.destination_snap_distance_m || 0).toFixed(0) + " m");
    if (data.destinationSnapFallback) {
      h += '<div class="nav-detail-metric"><span class="dm-label">Snap mode</span><span class="dm-val" style="color:#f59e0b">Extended (400-600m)</span></div>';
    }
    h += navDetailMetric("Mean congestion ratio", (selected.mean_ratio || 0).toFixed(4));
    h += navDetailMetric("Max congestion ratio", (selected.max_ratio || 0).toFixed(4));
    h += navDetailMetric(
      navLegacyFallback ? "Search time" : "Predicted travel time",
      (selected.search_time_seconds || 0).toFixed(3) + " s"
    );
    h += navDetailMetric("Request time", (data.request_time_seconds || 0).toFixed(3) + " s");
    h += navDetailMetric("Synthetic reverse edges", selected.synthetic_reverse_edges);
    if (selected.edge_count > 0) {
      h += '<div class="nav-detail-segments">' + selected.edge_count + ' road segments in route</div>';
    }
    var warnings = (selected.warnings && selected.warnings.length)
      ? selected.warnings
      : (data.warnings || []);
    if (warnings.length > 0) {
      h += '<div class="nav-detail-warnings">';
      warnings.forEach(function (w) { h += escHtml(w) + "<br>"; });
      h += '</div>';
    }
    h += '</div></div>';

    navBottomCard.innerHTML = h;
  }

  function navDetailMetric(label, value) {
    return '<div class="nav-detail-metric"><span class="dm-label">' + escHtml(label) +
      '</span><span class="dm-val">' + escHtml(value) + '</span></div>';
  }

  // ── Geolocation ──────────────────────────────────────────────
  btnLocation.addEventListener("click", function () {
    if (!navigator.geolocation) {
      showStatus(originStatus, "Geolocation is not supported by your browser.", "error");
      return;
    }
    btnLocation.disabled = true;
    btnLocation.textContent = "Locating\u2026";
    hideStatus(originStatus);
    stopGpsTracking();

    navigator.geolocation.getCurrentPosition(
      function (pos) {
        var lat = pos.coords.latitude;
        var lon = pos.coords.longitude;
        setOrigin(lat, lon, lat.toFixed(4) + ", " + lon.toFixed(4), "REAL");
        showStatus(originStatus, "Location acquired: " + lat.toFixed(5) + ", " + lon.toFixed(5), "success");
        originHint.classList.add("hidden");
        btnLocation.disabled = false;
        btnLocation.textContent = "Use My Location";
        startGpsTracking();
      },
      function (err) {
        var msg;
        switch (err.code) {
          case err.PERMISSION_DENIED:
            msg = "Location permission denied. Please allow location access or use Delhi Demo Location.";
            break;
          case err.POSITION_UNAVAILABLE:
            msg = "Location information is unavailable.";
            break;
          case err.TIMEOUT:
            msg = "Location request timed out. Please try again.";
            break;
          default:
            msg = "An unknown error occurred while retrieving location.";
        }
        showStatus(originStatus, msg, "error");
        btnLocation.disabled = false;
        btnLocation.textContent = "Use My Location";
      },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 }
    );
  });

  // ── Delhi demo location ──────────────────────────────────────
  var DELHI_DEMO = { lat: 28.5692, lon: 77.2090, label: "Safdarjung, Delhi (demo)" };

  btnDemo.addEventListener("click", function () {
    stopGpsTracking();
    setOrigin(DELHI_DEMO.lat, DELHI_DEMO.lon, DELHI_DEMO.label, "DEMO");
    showStatus(
      originStatus,
      "Demo origin: Safdarjung (" + DELHI_DEMO.lat + ", " + DELHI_DEMO.lon + ") \u2014 test coordinate, not your real location.",
      "info"
    );
    originHint.classList.add("hidden");
  });

  // ── Destination search ───────────────────────────────────────
  searchInput.addEventListener("input", function () {
    var q = searchInput.value.trim();
    var generation = autocompleteRequestState.updateQuery(q);
    clearTimeout(searchTimeout);
    searchTimeout = null;
    if (searchController) searchController.abort();
    searchController = null;
    resultsList.classList.add("hidden");
    resultsList.innerHTML = "";
    searchSpinner.classList.add("hidden");
    hideStatus(destStatus);
    if (q.length < 2) return;

    searchTimeout = setTimeout(function () {
      searchTimeout = null;
      var request = autocompleteRequestState.beginRequest(q, generation);
      if (request) doSearch(q, request);
    }, 300);
  });

  async function doSearch(q, request) {
    if (!autocompleteRequestState.isCurrent(request, searchInput.value)) return;
    searchSpinner.classList.remove("hidden");

    var url = "/api/places?q=" + encodeURIComponent(q) + "&limit=5";
    if (origin) { url += "&lat=" + origin.lat + "&lon=" + origin.lon; }
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    searchController = controller;

    try {
      var resp = await fetch(url, controller ? { signal: controller.signal } : {});
      if (!autocompleteRequestState.isCurrent(request, searchInput.value)) return;
      if (!resp.ok) {
        var body = await resp.json().catch(function () { return {}; });
        throw new Error(body.detail || "Server returned " + resp.status);
      }
      var data = await resp.json();
      if (!autocompleteRequestState.isCurrent(request, searchInput.value)) return;

      if (!data.results || data.results.length === 0) {
        resultsList.innerHTML = '<div class="empty">No results for "' + escHtml(q) + '"</div>';
        resultsList.classList.remove("hidden");
        return;
      }
      renderResults(data.results);
    } catch (e) {
      if (e && e.name === "AbortError") return;
      if (!autocompleteRequestState.isCurrent(request, searchInput.value)) return;
      showStatus(destStatus, "Search failed: " + e.message, "error");
    } finally {
      if (autocompleteRequestState.isCurrent(request, searchInput.value)) {
        searchSpinner.classList.add("hidden");
      }
      if (searchController === controller) searchController = null;
    }
  }

  function renderResults(results) {
    resultsList.innerHTML = "";
    results.forEach(function (r) {
      var div = document.createElement("div");
      div.className = "result-item";
      div.innerHTML =
        '<div class="name">' + escHtml(r.name || "Unnamed") + "</div>" +
        '<div class="detail">' + escHtml(r.display_name || "") + "</div>";
      div.addEventListener("click", function () {
        setDestination(r.latitude, r.longitude, r.name || "Unnamed", r.display_name, r);
        resultsList.classList.add("hidden");
        resultsList.innerHTML = "";
        searchInput.value = r.name || "Unnamed";
        hideStatus(destStatus);
        showStatus(destStatus, "Selected: " + (r.name || "Unnamed"), "success");
        openPlaceDetails(r);
        showNavigation();
        if (!lastRouteData) showPlacePreview(r);
      });
      resultsList.appendChild(div);
    });
    resultsList.classList.remove("hidden");
  }

  // ── Find route ───────────────────────────────────────────────
  btnRoute.addEventListener("click", function () {
    if (!origin || !destination) return;
    var requestId = routeRequestState.begin();

    var dt = datetimeInput.value;
    if (!dt) {
      showStatus(routeStatus, "Please select a departure date/time.", "error");
      return;
    }

    var departureStr = dt.replace("T", " ").replace(/:\d{2}$/, "") + ":00";

    var payload = UiState.buildRouteRequestPayload(origin, destination, departureStr);

    // A failed or in-flight request must not leave stale route data on screen.
    lastRouteData = null;
    lastRouteSource = null;
    navRouteOptions = [];
    selectedRouteId = null;
    navRoutePolylines = {};
    if (navRouteLayer) clearNavMap();

    btnRoute.disabled = true;
    btnRoute.textContent = "Computing\u2026";
    hideStatus(routeStatus);
    navBottomCard.innerHTML = "";

    showStatus(routeStatus, "Computing route\u2026", "info");

    fetch("/route", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
      .then(function (resp) {
        return resp.json().then(function (body) {
          return { status: resp.status, body: body };
        });
      })
      .then(function (res) {
        if (!routeRequestState.isCurrent(requestId)) return;
        btnRoute.disabled = false;
        btnRoute.textContent = "Find Route";
        hideStatus(routeStatus);

        var routeSource = UiState.describeRouteSource(res.status, res.body);
        if (!routeSource) {
          var detail = res.body && res.body.detail
            ? res.body.detail
            : "The route API did not return a successful route.";
          var friendly = humaniseRouteError(detail, res.status);
          showStatus(routeStatus, friendly, "error");
          logFieldTest({ success: false, error: detail });
          return;
        }

        lastRouteSource = routeSource.label;
        lastRouteData = res.body;
        drawRouteOnNavMap(res.body);
        renderNavResult(res.body);
        showNavigation();
        logFieldTest({
          success: true,
          originSnap: res.body.origin_snap_distance_m,
          destSnap: res.body.destination_snap_distance_m,
          distanceKm: res.body.distance_km,
          etaMin: res.body.eta_minutes,
          warnings: res.body.warnings || [],
          trafficSource: res.body.trafficSource || null,
          trafficDataAvailable: res.body.trafficDataAvailable || false,
          trafficIncidentCount: res.body.trafficIncidentCount || 0,
        });
      })
      .catch(function (e) {
        if (!routeRequestState.isCurrent(requestId)) return;
        btnRoute.disabled = false;
        btnRoute.textContent = "Find Route";
        showStatus(routeStatus, "Network error: " + e.message, "error");
        logFieldTest({ success: false, error: "network: " + e.message });
      });
  });

  // ── Back button ──────────────────────────────────────────────
  btnBack.addEventListener("click", function () {
    showPlanning();
  });

  // ── Nav bottom card delegated events ─────────────────────────
  navBottomCard.addEventListener("click", function (e) {
    var target = e.target.closest("[data-action]");
    if (!target) return;
    var action = target.getAttribute("data-action");

    if (action === "select-route") {
      var index = parseInt(target.getAttribute("data-route-index"), 10);
      if (!isNaN(index) && navRouteOptions[index]) {
        selectRoute(navRouteOptions[index].id);
      }
      return;
    }

    if (action === "toggle-nav-details") {
      var body = navBottomCard.querySelector("#nav-details-body");
      if (body) {
        body.classList.toggle("open");
        target.classList.toggle("open");
        navDetailsOpen = body.classList.contains("open");
      }
    }
  });

  // ── Error humanisation ───────────────────────────────────────
  function humaniseRouteError(detail, status) {
    if (typeof detail !== "string") detail = JSON.stringify(detail);

    var snapFailure = UiState.describeSnapFailure(detail);
    if (snapFailure) return snapFailure;

    if (detail.indexOf("snap radius") !== -1) {
      var isOrigin = detail.indexOf("Origin:") === 0;
      var isDest = detail.indexOf("Destination:") === 0;

      if (isDest) {
        return "The destination is outside the supported Delhi/NCR area. Try a destination closer to a major road within Delhi, or use the Delhi Demo Location as your origin for testing.";
      }
      if (isOrigin && originType === "DEMO") {
        return "The demo origin could not be matched to the road network. This is unexpected — please try again.";
      }
      return "PredictRoute currently supports Delhi/NCR only. Try a location within Delhi/NCR, or use Delhi Demo Location for testing.";
    }
    if (detail.indexOf("disconnected") !== -1 || detail.indexOf("strongly connected") !== -1) {
      var isOriginDC = detail.indexOf("Origin:") === 0;
      if (isOriginDC) {
        return "The origin is in a disconnected area of the road network and cannot reach the destination.";
      }
      return "The destination is in an unreachable area of the road network.";
    }
    if (detail.indexOf("Routing error") !== -1 || detail.indexOf("UNREACHABLE") !== -1) {
      return "No route could be found between the selected origin and destination. They may be in disconnected parts of the road network.";
    }
    return "An error occurred while computing the route. Please try again.";
  }

  // ── Field-test logging ───────────────────────────────────────
  var LOG_KEY = "predictroute_field_test_log";

  function logFieldTest(result) {
    var entry = {
      ts: new Date().toISOString(),
      originType: originType || "UNKNOWN",
      destLabel: destination ? destination.label : null,
      success: result.success,
      originSnapM: result.originSnap != null ? Math.round(result.originSnap) : null,
      destSnapM: result.destSnap != null ? Math.round(result.destSnap) : null,
      distanceKm: result.distanceKm != null ? +result.distanceKm.toFixed(2) : null,
      etaMin: result.etaMin != null ? +result.etaMin.toFixed(1) : null,
      warnings: result.warnings || [],
      error: result.error || null,
      liveTrackingStarted: result.liveTrackingStarted || null,
      liveTrackingError: result.liveTrackingError || null,
      liveTrackingStopped: result.liveTrackingStopped || null,
      trafficSource: result.trafficSource || null,
      trafficDataAvailable: result.trafficDataAvailable != null ? result.trafficDataAvailable : null,
      trafficIncidentCount: result.trafficIncidentCount != null ? result.trafficIncidentCount : null,
    };
    try {
      var log = JSON.parse(localStorage.getItem(LOG_KEY) || "[]");
      log.push(entry);
      localStorage.setItem(LOG_KEY, JSON.stringify(log));
    } catch (e) { /* localStorage unavailable */ }
  }

  window.predictRouteExportLog = function () {
    try { return JSON.parse(localStorage.getItem(LOG_KEY) || "[]"); }
    catch (e) { return []; }
  };
  window.predictRouteClearLog = function () { localStorage.removeItem(LOG_KEY); };

  // ── Footer buttons ───────────────────────────────────────────
  $("#btn-export-log").addEventListener("click", function () {
    var l = window.predictRouteExportLog();
    if (!l.length) { alert("No test log entries yet."); return; }
    var blob = new Blob([JSON.stringify(l, null, 2)], { type: "application/json" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "predictroute_field_test_log.json";
    a.click();
  });

  $("#btn-clear-log").addEventListener("click", function () {
    if (confirm("Clear all test log entries?")) {
      window.predictRouteClearLog();
      alert("Log cleared.");
    }
  });

  // ── Cleanup GPS tracking on page unload ──────────────────────
  window.addEventListener("beforeunload", function () {
    stopGpsTracking();
  });
})();
