import { useCallback, useReducer } from 'react';
import { initialRouteState, routeReducer } from '../store/routeReducer.js';

export function useRoutePlanner() {
  const [state, dispatch] = useReducer(routeReducer, initialRouteState);

  const setLocation = useCallback((field, value) => dispatch({ type: 'set-location', field, value }), [dispatch]);
  const selectLocation = useCallback((field, place) => dispatch({ type: 'select-location', field, place }), [dispatch]);
  const setDestinationFromPoi = useCallback((place) => dispatch({ type: 'set-destination-from-poi', place }), [dispatch]);
  const swapLocations = useCallback(() => dispatch({ type: 'swap-locations' }), [dispatch]);
  const setTravelMode = useCallback((mode) => dispatch({ type: 'set-travel-mode', mode }), [dispatch]);
  const setEnergyProfileField = useCallback((field, value) => dispatch({
    type: 'set-energy-profile-field',
    field,
    value,
  }), [dispatch]);
  const toggleNearbyCategory = useCallback((category) => dispatch({ type: 'toggle-nearby-category', category }), [dispatch]);
  const beginRouteRequest = useCallback((requestId) => dispatch({
    type: 'begin-route-request',
    requestId,
  }), [dispatch]);
  const showRoutes = useCallback((routes, requestId, response, resolvedPlaces) => dispatch({
    type: 'show-routes',
    routes,
    requestId,
    response,
    resolvedPlaces,
  }), [dispatch]);
  const failRouteRequest = useCallback((requestId, error) => dispatch({
    type: 'fail-route-request',
    requestId,
    error,
  }), [dispatch]);
  const setRouteError = useCallback((error) => dispatch({
    type: 'set-route-error',
    error,
  }), [dispatch]);
  const clearRoutes = useCallback(() => dispatch({ type: 'clear-routes' }), [dispatch]);
  const selectRoute = useCallback((routeId) => dispatch({ type: 'select-route', routeId }), [dispatch]);
  const editRoute = useCallback(() => dispatch({ type: 'edit-route' }), [dispatch]);

  return {
    state,
    setLocation,
    selectLocation,
    setDestinationFromPoi,
    swapLocations,
    setTravelMode,
    setEnergyProfileField,
    toggleNearbyCategory,
    beginRouteRequest,
    showRoutes,
    failRouteRequest,
    setRouteError,
    clearRoutes,
    selectRoute,
    editRoute,
  };
}
