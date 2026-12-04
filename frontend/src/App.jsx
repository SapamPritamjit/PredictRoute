import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Navbar from './components/Navbar/Navbar.jsx';
import MapView from './components/MapView/MapView.jsx';
import RoutePlanner from './components/RoutePlanner/RoutePlanner.jsx';
import TrafficLegend from './components/TrafficLegend/TrafficLegend.jsx';
import { useRoutePlanner } from './hooks/useRoutePlanner.js';
import {
  canSubmitRoute,
  friendlyRouteErrorMessage,
  getRouteEligibilityMessage,
  isGraphSnapFailure,
  requestRoute,
} from './services/predictRouteApi.js';
import {
  routeEndpointsFromResponse,
  routeGeometriesFromResponse,
  routeOptionsFromResponse,
} from './services/routeGeometry.js';
import { normalizePoiBounds } from './services/poiDiscovery.js';
import { useNearbyPois, useNearbyRoutePois } from './hooks/useNearbyPois.js';
import { RESOURCE_BUDGETS } from './services/resourceBudgets.js';

const RouteResults = lazy(() => import('./components/RouteResults/RouteResults.jsx'));

export default function App() {
  const { state, ...actions } = useRoutePlanner();
  const [mapBounds, setMapBounds] = useState(null);
  const viewportPoiState = useNearbyPois(
    state.routes.length > 0 ? [] : state.nearbyCategories,
    state.routes.length > 0 ? null : mapBounds,
  );
  const [selectedPoi, setSelectedPoi] = useState(null);
  const routeRequestRef = useRef(null);
  const routeRequestIdRef = useRef(0);

  const routeGeometries = useMemo(() => {
    const startedAt = globalThis.performance?.now?.() ?? Date.now();
    const geometries = routeGeometriesFromResponse(state.routeResponse);
    if (state.routeResponse && import.meta.env?.DEV) {
      const processingMs = (globalThis.performance?.now?.() ?? Date.now()) - startedAt;
      console.debug('[Route] Geometry preparation (JavaScript only)', {
        alternatives: geometries.length,
        vertices: geometries.reduce((total, geometry) => total + geometry.positions.length, 0),
        processingMs: Number(processingMs.toFixed(2)),
        renderingAndPaintMeasured: false,
      });
    }
    return geometries;
  }, [state.routeResponse]);
  const routeEndpoints = useMemo(
    () => routeEndpointsFromResponse(state.routeResponse),
    [state.routeResponse],
  );
  const selectedRouteGeometry = useMemo(
    () => routeGeometries.find((geometry) => geometry.id === state.selectedRouteId) ?? null,
    [routeGeometries, state.selectedRouteId],
  );
  const routePoiState = useNearbyRoutePois(
    state.routes.length > 0 ? state.nearbyCategories : [],
    selectedRouteGeometry?.roadPositions ?? null,
    undefined,
    RESOURCE_BUDGETS.poi.routeCorridorMeters,
  );
  const nearbyPoiState = state.routes.length > 0 ? routePoiState : viewportPoiState;
  const {
    places: pois,
    loading: isLoadingPois,
    error: poiError,
    freshness: poiFreshness,
    broadZoom: isBroadPoiZoom = false,
    retry: retryPois,
  } = nearbyPoiState;
  const handleViewportChange = useCallback((bounds) => {
    const normalized = normalizePoiBounds(bounds);
    setMapBounds((current) => (
      JSON.stringify(normalizePoiBounds(current)) === JSON.stringify(normalized)
        ? current
        : normalized
    ));
  }, []);

  const cancelPendingRoute = useCallback(() => {
    routeRequestIdRef.current += 1;
    routeRequestRef.current?.abort();
    routeRequestRef.current = null;
  }, []);
  const handleClosePoi = useCallback(() => setSelectedPoi(null), []);
  const handlePoiDirections = useCallback((place) => {
    cancelPendingRoute();
    setSelectedPoi(null);
    actions.setDestinationFromPoi(place);
  }, [actions.setDestinationFromPoi, cancelPendingRoute]);

  useEffect(() => () => {
    routeRequestIdRef.current += 1;
    routeRequestRef.current?.abort();
  }, []);
  useEffect(() => {
    if (selectedPoi?.source !== 'photon' && selectedPoi && !state.nearbyCategories.includes(selectedPoi.category)) {
      setSelectedPoi(null);
    }
  }, [state.nearbyCategories, selectedPoi]);

  const handleFindRoute = useCallback(async (event) => {
    event.preventDefault();
    if (!canSubmitRoute(state.originPlace, state.destinationPlace)) {
      actions.setRouteError(getRouteEligibilityMessage(state.originPlace, state.destinationPlace));
      return;
    }

    routeRequestRef.current?.abort();
    const requestId = routeRequestIdRef.current + 1;
    routeRequestIdRef.current = requestId;
    const controller = new AbortController();
    routeRequestRef.current = controller;
    actions.beginRouteRequest(requestId);
    setSelectedPoi(null);
    const { originPlace: origin, destinationPlace: destination } = state;

    const requestStartedAt = globalThis.performance?.now?.() ?? Date.now();
    try {
      const response = await requestRoute(origin, destination, {
        signal: controller.signal,
        travelMode: state.travelMode,
        energyType: state.energyProfile.energyType,
      });
      if (controller.signal.aborted || routeRequestIdRef.current !== requestId) return;

      const requestDurationMs = (globalThis.performance?.now?.() ?? Date.now()) - requestStartedAt;
      console.info('[Route] Request completed', {
        frontendRequestMs: Number(requestDurationMs.toFixed(2)),
        backendProcessingMs: Number.isFinite(response.request_time_seconds)
          ? Number((response.request_time_seconds * 1000).toFixed(2))
          : null,
        backendStagesMs: {
          snapping: Number.isFinite(response.timing_snap_seconds)
            ? response.timing_snap_seconds * 1000 : null,
          prediction: Number.isFinite(response.timing_prediction_seconds)
            ? response.timing_prediction_seconds * 1000 : null,
          tomtom: Number.isFinite(response.timing_tomtom_seconds)
            ? response.timing_tomtom_seconds * 1000 : null,
          weighting: Number.isFinite(response.timing_weight_seconds)
            ? response.timing_weight_seconds * 1000 : null,
          routeGeneration: Number.isFinite(response.timing_route_generation_seconds)
            ? response.timing_route_generation_seconds * 1000 : null,
        },
        alternatives: response.route_options?.length ?? 0,
      });

      const geometries = routeGeometriesFromResponse(response);
      const routes = routeOptionsFromResponse(response, geometries);
      if (routes.length === 0) {
        throw new Error('The routing service did not return usable route alternatives.');
      }

      actions.showRoutes(routes, requestId, response, {
        origin: origin.display_name || origin.name,
        destination: destination.display_name || destination.name,
      });
    } catch (error) {
      if (!controller.signal.aborted && routeRequestIdRef.current === requestId) {
        controller.abort();
        if (isGraphSnapFailure(error) && import.meta.env?.DEV) {
          console.error('[PredictRoute] Graph snap rejection', {
            origin: { latitude: origin.latitude, longitude: origin.longitude },
            destination: { latitude: destination.latitude, longitude: destination.longitude },
            backendError: error.responseBody || error.message,
          });
        }
        actions.failRouteRequest(requestId, friendlyRouteErrorMessage(error));
      }
    } finally {
      if (
        routeRequestRef.current === controller
          && routeRequestIdRef.current === requestId
      ) {
        routeRequestRef.current = null;
      }
    }
  }, [state, actions.beginRouteRequest, actions.failRouteRequest, actions.setRouteError, actions.showRoutes]);

  const handleLocationChange = useCallback((field, value) => {
    if (state[field] === value) return;
    cancelPendingRoute();
    actions.setLocation(field, value);
    setSelectedPoi(null);
  }, [actions.setLocation, cancelPendingRoute, state]);

  const handleLocationSelect = useCallback((field, place) => {
    cancelPendingRoute();
    actions.selectLocation(field, place);
    setSelectedPoi(field === 'destination' ? {
      ...place,
      source: 'photon',
      category_label: place.place_type || 'Photon place search',
      address: place.display_name,
    } : null);
  }, [actions.selectLocation, cancelPendingRoute]);

  const handleSwapLocations = useCallback(() => {
    cancelPendingRoute();
    actions.swapLocations();
    setSelectedPoi(null);
  }, [actions.swapLocations, cancelPendingRoute]);
  const handleEditRoute = useCallback(() => {
    cancelPendingRoute();
    actions.editRoute();
  }, [actions.editRoute, cancelPendingRoute]);

  return (
    <main className={`app-shell${state.routes.length ? ' app-shell--routes' : ''}${selectedPoi ? ' app-shell--place-selected' : ''}`}>
      <MapView
        routes={state.routes}
        selectedRouteId={state.selectedRouteId}
        pois={pois}
        onViewportChange={handleViewportChange}
        routeGeometries={routeGeometries}
        routeEndpoints={routeEndpoints}
        selectedPoi={selectedPoi}
        onSelectPoi={setSelectedPoi}
        onClosePoi={handleClosePoi}
        onPoiDirections={handlePoiDirections}
      />
      <Navbar hasApiRoute={state.routes.length > 0} />
      <div className="planner-stack">
        <RoutePlanner
          expanded={state.plannerExpanded}
          origin={state.origin}
          destination={state.destination}
          originPlace={state.originPlace}
          destinationPlace={state.destinationPlace}
          travelMode={state.travelMode}
          energyProfile={state.energyProfile}
          onEnergyProfileChange={actions.setEnergyProfileField}
          nearbyCategories={state.nearbyCategories}
          poiLoading={isLoadingPois}
          poiError={poiError}
          poiCount={pois.length}
          poiFreshness={poiFreshness}
          poiBroadZoom={isBroadPoiZoom}
          onPoiRetry={retryPois}
          onLocationChange={handleLocationChange}
          onLocationSelect={handleLocationSelect}
          onSwap={handleSwapLocations}
          onTravelModeChange={actions.setTravelMode}
          onNearbyCategoryToggle={actions.toggleNearbyCategory}
          onFindRoute={handleFindRoute}
          onEdit={handleEditRoute}
          isLoading={state.isLoadingRoute}
          errorMessage={state.routeError}
        />
        {state.routes.length > 0 && (
          <Suspense fallback={<div className="floating-card route-results" role="status" aria-busy="true">Preparing route alternatives…</div>}>
            <RouteResults
              routes={state.routes}
              selectedRouteId={state.selectedRouteId}
              resolvedPlaces={state.resolvedPlaces}
              travelMode={state.travelMode}
              energyProfile={state.energyProfile}
              onEnergyProfileChange={actions.setEnergyProfileField}
              onTravelModeChange={actions.setTravelMode}
              nearbyCategories={state.nearbyCategories}
              poiLoading={isLoadingPois}
              poiError={poiError}
              poiCount={pois.length}
              poiFreshness={poiFreshness}
              corridorMeters={RESOURCE_BUDGETS.poi.routeCorridorMeters}
              onNearbyCategoryToggle={actions.toggleNearbyCategory}
              onPoiRetry={retryPois}
              onSelectRoute={actions.selectRoute}
            />
          </Suspense>
        )}
      </div>
      <TrafficLegend variant="floating" />
    </main>
  );
}
