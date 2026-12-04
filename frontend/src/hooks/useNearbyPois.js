import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  filterPoisByCategories,
  createDebouncedTask,
  isBroadPoiZoom,
  poiDiscoveryEligibility,
  poiRequestKey,
  poiRouteRequestKey,
  POI_ZOOM_IN_MESSAGE,
  selectPoisForDisplay,
} from '../services/poiDiscovery.js';
import { poiDiscoveryService } from '../services/poiService.js';
import { RESOURCE_BUDGETS } from '../services/resourceBudgets.js';

const DEBOUNCE_MS = RESOURCE_BUDGETS.poi.debounceMs;
export const POI_PROVIDER_FAILURE_MESSAGE = 'Nearby places are temporarily unavailable. Geoapify Places is busy. Please try again shortly.';

export function poiProviderErrorMessage(error) {
  if (error?.code === 'AREA_TOO_LARGE') return POI_ZOOM_IN_MESSAGE;
  if (error?.code === 'TIMEOUT' || error?.cause?.code === 'TIMEOUT') {
    return 'Geoapify Places discovery timed out. Please try again shortly.';
  }
  const providerError = error?.cause;
  if (providerError?.status === 429 && typeof providerError.message === 'string') {
    return providerError.message;
  }
  if (providerError?.providerFailure && typeof providerError.message === 'string') {
    return providerError.message;
  }
  return POI_PROVIDER_FAILURE_MESSAGE;
}

function freshnessForPlaces(places) {
  const hasCached = places.some((place) => place.discoveryStatus === 'cached');
  const hasLive = places.some((place) => place.discoveryStatus !== 'cached');
  if (hasCached && hasLive) return 'mixed';
  if (hasCached) return 'cached';
  if (hasLive) return 'live';
  return '';
}

export async function executePoiDiscoveryRequest({
  service = poiDiscoveryService,
  bounds,
  categories,
  signal,
  forceRefresh = false,
  requestId,
  isCurrent = () => true,
  onResult = () => {},
  onProgress = () => {},
  onFailure = () => {},
} = {}) {
  if (!poiRequestKey(categories, bounds)) return 'ineligible';
  if (signal?.aborted) return 'cancelled';

  try {
    const places = await service.discover({
      bounds,
      categories,
      signal,
      forceRefresh,
      requestId,
      onProgress: (partialPlaces) => {
        if (signal?.aborted || !isCurrent()) return;
        onProgress(filterPoisByCategories(partialPlaces, categories));
      },
    });
    if (signal?.aborted) return 'cancelled';
    if (!isCurrent()) return 'stale-response';
    onResult(filterPoisByCategories(places, categories));
    return 'success';
  } catch (error) {
    if (signal?.aborted || error?.name === 'AbortError') return 'cancelled';
    if (!isCurrent()) return 'stale-error';
    onFailure(error);
    return 'failure';
  }
}

export async function executePoiRouteDiscoveryRequest({
  service = poiDiscoveryService,
  routeCoordinates,
  corridorMeters,
  categories,
  signal,
  forceRefresh = false,
  requestId,
  isCurrent = () => true,
  onResult = () => {},
  onFailure = () => {},
} = {}) {
  if (!poiRouteRequestKey(categories, routeCoordinates, corridorMeters)) return 'ineligible';
  if (signal?.aborted) return 'cancelled';

  try {
    const places = await service.discoverAlongRoute({
      routeCoordinates,
      corridorMeters,
      categories,
      signal,
      forceRefresh,
      requestId,
    });
    if (signal?.aborted) return 'cancelled';
    if (!isCurrent()) return 'stale-response';
    onResult(filterPoisByCategories(places, categories));
    return 'success';
  } catch (error) {
    if (signal?.aborted || error?.name === 'AbortError') return 'cancelled';
    if (!isCurrent()) return 'stale-error';
    onFailure(error);
    return 'failure';
  }
}

export function useNearbyRoutePois(
  categories,
  routeCoordinates,
  service = poiDiscoveryService,
  corridorMeters = RESOURCE_BUDGETS.poi.routeCorridorMeters,
) {
  const [state, setState] = useState({ places: [], loading: false, error: '', key: '' });
  const [retryVersion, setRetryVersion] = useState(0);
  const schedulerRef = useRef(null);
  const requestSequenceRef = useRef(0);
  const retryKeyRef = useRef('');
  const key = useMemo(
    () => poiRouteRequestKey(categories, routeCoordinates, corridorMeters),
    [categories, routeCoordinates, corridorMeters],
  );

  if (!schedulerRef.current) schedulerRef.current = createDebouncedTask(DEBOUNCE_MS);

  const retry = useCallback(() => {
    if (!key) return;
    retryKeyRef.current = key;
    setRetryVersion((version) => version + 1);
  }, [key]);

  useEffect(() => {
    if (!key) {
      schedulerRef.current.cancel();
      retryKeyRef.current = '';
      setState({ places: [], loading: false, error: '', key: '' });
      return undefined;
    }

    const forceRefresh = retryKeyRef.current === key;
    if (retryKeyRef.current && !forceRefresh) retryKeyRef.current = '';
    const requestId = `route-hook-${++requestSequenceRef.current}`;
    const controller = new AbortController();
    let isCurrent = true;
    setState({ places: [], loading: true, error: '', key });
    schedulerRef.current.schedule(key, async () => {
      try {
        await executePoiRouteDiscoveryRequest({
          service,
          routeCoordinates,
          corridorMeters,
          categories,
          signal: controller.signal,
          forceRefresh,
          requestId,
          isCurrent: () => isCurrent,
          onResult: (places) => setState({ places, loading: false, error: '', key }),
          onFailure: (error) => {
            setState({
              places: Array.isArray(error?.stalePlaces)
                ? filterPoisByCategories(error.stalePlaces, categories)
                : [],
              loading: false,
              error: poiProviderErrorMessage(error),
              key,
            });
          },
        });
      } finally {
        if (forceRefresh && retryKeyRef.current === key) retryKeyRef.current = '';
        if (isCurrent) {
          setState((current) => (
            current.key === key && current.loading
              ? { ...current, loading: false }
              : current
          ));
        }
      }
    });

    return () => {
      isCurrent = false;
      schedulerRef.current.cancel(key);
      controller.abort('Selected route, category, retry, or hook lifecycle changed.');
    };
  }, [key, retryVersion, service]);

  const current = state.key === key;
  const places = current ? state.places : [];
  return {
    places,
    loading: current ? state.loading : Boolean(key),
    error: current ? state.error : '',
    freshness: freshnessForPlaces(places),
    retry,
  };
}

export function useNearbyPois(categories, bounds, service = poiDiscoveryService) {
  const [state, setState] = useState({ places: [], loading: false, error: '' });
  const [retryVersion, setRetryVersion] = useState(0);
  const schedulerRef = useRef(null);
  const requestSequenceRef = useRef(0);
  const retryKeyRef = useRef('');
  const key = poiRequestKey(categories, bounds);

  if (!schedulerRef.current) schedulerRef.current = createDebouncedTask(DEBOUNCE_MS);

  const retry = useCallback(() => {
    if (!key) return;
    retryKeyRef.current = key;
    setRetryVersion((version) => version + 1);
  }, [key]);
  const eligibility = poiDiscoveryEligibility(categories, bounds);
  const diagnostics = {
    selectedCategory: eligibility.selectedCategories.length === 1
      ? eligibility.selectedCategories[0]
      : null,
    selectedCategories: eligibility.selectedCategories,
    zoom: eligibility.zoom,
    zoomThreshold: eligibility.zoomThreshold,
    discoveryEligible: eligibility.eligible,
    requestKeyAvailable: Boolean(key),
    reason: eligibility.reason,
    areaKm2: eligibility.areaKm2,
    plannedCells: eligibility.plannedCells,
    maxCells: eligibility.maxCells,
    bounds: bounds ? {
      south: bounds.south,
      west: bounds.west,
      north: bounds.north,
      east: bounds.east,
    } : null,
  };
  const diagnosticsKey = JSON.stringify(diagnostics);

  useEffect(() => {
    if (import.meta.env?.DEV) console.debug('[POI] Discovery eligibility', diagnostics);
  }, [diagnosticsKey]);

  useEffect(() => {
    if (!key) {
      schedulerRef.current.cancel();
      retryKeyRef.current = '';
      setState({ places: [], loading: false, error: '' });
      return undefined;
    }

    const forceRefresh = retryKeyRef.current === key;
    if (retryKeyRef.current && !forceRefresh) retryKeyRef.current = '';

    const requestId = `hook-${++requestSequenceRef.current}`;
    const controller = new AbortController();
    let isCurrent = true;
    let requestStarted = false;
    if (import.meta.env?.DEV) {
      console.debug('[POI] Hook discovery scheduled', {
        requestId,
        hookDiscoverySchedules: 1,
        viewportCellsGenerated: diagnostics.plannedCells,
        selectedCategories: diagnostics.selectedCategories,
        zoom: diagnostics.zoom,
      });
    }
    setState((current) => ({ ...current, loading: true, error: '' }));
    schedulerRef.current.schedule(key, async () => {
      requestStarted = true;
      try {
        const outcome = await executePoiDiscoveryRequest({
          service,
          bounds,
          categories,
          signal: controller.signal,
          forceRefresh,
          requestId,
          isCurrent: () => isCurrent,
          onProgress: (places) => {
            setState((current) => ({ ...current, places, loading: true, error: '' }));
          },
          onResult: (places) => {
            setState({ places, loading: false, error: '' });
          },
          onFailure: (error) => {
            if (import.meta.env?.DEV) {
              console.warn('[POI] Nearby discovery failed', {
                requestId,
                selectedCategories: diagnostics.selectedCategories,
                zoom: diagnostics.zoom,
                status: error?.status ?? error?.cause?.status ?? null,
                code: error?.code ?? null,
                message: error instanceof Error ? error.message : String(error),
              });
            }
            setState((current) => ({
              places: Array.isArray(error?.stalePlaces)
                ? filterPoisByCategories(error.stalePlaces, categories)
                : current.places,
              loading: false,
              error: poiProviderErrorMessage(error),
            }));
          },
        });

        if (import.meta.env?.DEV && outcome === 'cancelled') {
          console.debug('[POI] Discovery cancelled', {
            requestId,
            selectedCategories: diagnostics.selectedCategories,
            zoom: diagnostics.zoom,
            reason: controller.signal.reason ?? 'AbortError',
          });
        } else if (import.meta.env?.DEV && outcome === 'stale-response') {
          console.debug('[POI] Ignored stale viewport response', {
            requestId,
            selectedCategories: diagnostics.selectedCategories,
            zoom: diagnostics.zoom,
          });
        } else if (import.meta.env?.DEV && outcome === 'stale-error') {
          console.debug('[POI] Ignored stale viewport failure', {
            requestId,
            selectedCategories: diagnostics.selectedCategories,
            zoom: diagnostics.zoom,
          });
        }
      } finally {
        if (forceRefresh && retryKeyRef.current === key) retryKeyRef.current = '';
        if (isCurrent) {
          setState((current) => (current.loading ? { ...current, loading: false } : current));
        }
      }
    });

    return () => {
      isCurrent = false;
      schedulerRef.current.cancel(key);
      const reason = 'Viewport, category, retry, or hook lifecycle changed.';
      if (import.meta.env?.DEV) {
        console.debug(requestStarted ? '[POI] Cancelling obsolete discovery' : '[POI] Cancelled pending discovery', {
          requestId,
          selectedCategories: diagnostics.selectedCategories,
          zoom: diagnostics.zoom,
          reason,
        });
      }
      controller.abort(reason);
    };
  }, [key, retryVersion, service]);

  const places = useMemo(() => selectPoisForDisplay(state.places, {
    bounds,
    zoom: bounds?.zoom,
    categories,
  }), [state.places, bounds, categories]);
  return {
    ...state,
    places,
    freshness: freshnessForPlaces(places),
    broadZoom: isBroadPoiZoom(bounds?.zoom),
    retry,
  };
}
