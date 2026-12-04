import {
  filterPoisByCategories,
  isBroadPoiZoom,
  normalizePoiBounds,
  normalizePoiCategories,
  normalizePoiRouteCoordinates,
  poiBoundsAreaKm2,
  poiViewportPlanForBounds,
  POI_ZOOM_IN_MESSAGE,
  MAX_POI_SEARCH_AREA_KM2,
  poiRouteRequestKey,
} from './poiDiscovery.js';
import { createGeoapifyPoiProvider } from './geoapifyPoiProvider.js';
import { RESOURCE_BUDGETS } from './resourceBudgets.js';

let nextViewportDiscoveryId = 0;

function createAbortError() {
  const error = new Error('The operation was aborted.');
  error.name = 'AbortError';
  return error;
}

function copyPlaces(places, discoveryStatus) {
  return places.map((place) => ({
    ...place,
    position: [...place.position],
    discoveryStatus,
  }));
}

function uniquePlaces(places, status) {
  const unique = new Map();
  for (const place of places) {
    if (!place || unique.has(place.id)) continue;
    unique.set(place.id, { ...place, discoveryStatus: status ?? place.discoveryStatus });
  }
  return [...unique.values()];
}

function createRequestQueue(concurrency) {
  let active = 0;
  const queue = [];

  function removeQueued(job) {
    const index = queue.indexOf(job);
    if (index < 0) return false;
    queue.splice(index, 1);
    job.signal?.removeEventListener('abort', job.abort);
    job.reject(createAbortError());
    return true;
  }

  function drain() {
    while (active < concurrency && queue.length > 0) {
      const job = queue.shift();
      job.signal?.removeEventListener('abort', job.abort);
      if (job.signal?.aborted) {
        job.reject(createAbortError());
        continue;
      }

      active += 1;
      Promise.resolve()
        .then(() => {
          if (job.signal?.aborted) throw createAbortError();
          return job.task(job.signal);
        })
        .then(job.resolve, job.reject)
        .finally(() => {
          active -= 1;
          drain();
        });
    }
  }

  return {
    run(task, signal) {
      if (signal?.aborted) return Promise.reject(createAbortError());
      return new Promise((resolve, reject) => {
        const job = { task, signal, resolve, reject, abort: null };
        job.abort = () => removeQueued(job);
        signal?.addEventListener('abort', job.abort, { once: true });
        queue.push(job);
        drain();
      });
    },
  };
}

function subscribeToSharedRequest(entry, signal) {
  if (signal?.aborted) return Promise.reject(createAbortError());
  entry.subscribers += 1;

  return new Promise((resolve, reject) => {
    let released = false;
    const release = () => {
      if (released) return false;
      released = true;
      signal?.removeEventListener('abort', abort);
      entry.subscribers -= 1;
      if (!entry.settled && entry.subscribers === 0) {
        entry.controller.abort();
        entry.onCancel?.();
      }
      return true;
    };
    const abort = () => {
      if (release()) reject(createAbortError());
    };
    signal?.addEventListener('abort', abort, { once: true });
    entry.promise.then(
      (places) => {
        if (release()) resolve(places);
      },
      (error) => {
        if (release()) reject(error);
      },
    );
  });
}

export class PoiViewportDiscoveryError extends Error {
  constructor(message, options = {}) {
    super(message, options);
    this.name = 'PoiViewportDiscoveryError';
    this.code = options.code ?? null;
    this.stalePlaces = options.stalePlaces;
    this.failedCellCount = options.failedCellCount ?? 0;
  }
}

export function createPoiDiscoveryService(provider, {
  now = Date.now,
  cacheTtlMs = RESOURCE_BUDGETS.poi.cacheTtlMs,
  cacheMaxCells = RESOURCE_BUDGETS.poi.cacheMaxCells,
  cacheMaxPois = RESOURCE_BUDGETS.poi.cacheMaxPois,
  fetchedPerCell = RESOURCE_BUDGETS.poi.fetchedPerCell,
  maxConcurrentRequests = RESOURCE_BUDGETS.poi.maxConcurrentRequests,
  requestTimeoutMs = RESOURCE_BUDGETS.poi.requestTimeoutMs,
} = {}) {
  if (!provider || typeof provider.discover !== 'function') {
    throw new TypeError('A POI provider must implement discover().');
  }

  const cache = new Map();
  const inFlight = new Map();
  const boundedCacheTtlMs = Number.isFinite(cacheTtlMs) ? Math.max(0, cacheTtlMs) : RESOURCE_BUDGETS.poi.cacheTtlMs;
  const boundedCacheMaxCells = Number.isFinite(cacheMaxCells) ? Math.max(0, Math.floor(cacheMaxCells)) : RESOURCE_BUDGETS.poi.cacheMaxCells;
  const boundedCacheMaxPois = Number.isFinite(cacheMaxPois) ? Math.max(0, Math.floor(cacheMaxPois)) : RESOURCE_BUDGETS.poi.cacheMaxPois;
  const boundedFetchedPerCell = Number.isFinite(fetchedPerCell) ? Math.max(0, Math.floor(fetchedPerCell)) : RESOURCE_BUDGETS.poi.fetchedPerCell;
  const boundedConcurrency = Number.isFinite(maxConcurrentRequests)
    ? Math.max(1, Math.floor(maxConcurrentRequests))
    : RESOURCE_BUDGETS.poi.maxConcurrentRequests;
  const boundedRequestTimeoutMs = Number.isFinite(requestTimeoutMs)
    ? Math.max(1, Math.floor(requestTimeoutMs))
    : RESOURCE_BUDGETS.poi.requestTimeoutMs;
  let cachedPoiCount = 0;
  const requestQueue = createRequestQueue(boundedConcurrency);

  function removeCacheEntry(key) {
    const entry = cache.get(key);
    if (!entry) return;
    cachedPoiCount -= entry.places.length;
    cache.delete(key);
  }

  function getCachedEntry(key) {
    const entry = cache.get(key);
    if (!entry) return null;
    if (entry.expiresAt <= now()) {
      removeCacheEntry(key);
      return null;
    }
    cache.delete(key);
    cache.set(key, entry);
    return entry;
  }

  function storeCachedEntry(key, places) {
    removeCacheEntry(key);
    const limitedPlaces = uniquePlaces(places, 'live').slice(0, boundedFetchedPerCell);
    cache.set(key, { places: limitedPlaces, expiresAt: now() + boundedCacheTtlMs });
    cachedPoiCount += limitedPlaces.length;
    while (cache.size > boundedCacheMaxCells || cachedPoiCount > boundedCacheMaxPois) {
      const oldestKey = cache.keys().next().value;
      if (oldestKey === undefined) break;
      removeCacheEntry(oldestKey);
    }
    return limitedPlaces;
  }

  function startCellRequest(key, cell, categories, forceRefresh, metrics, requestId) {
    const controller = new AbortController();
    const entry = {
      controller,
      subscribers: 0,
      settled: false,
      timedOut: false,
      promise: null,
    };
    inFlight.set(key, entry);
    entry.onCancel = () => {
      if (inFlight.get(key) === entry) inFlight.delete(key);
    };
    let timeoutId = null;

    entry.promise = requestQueue.run((requestSignal) => new Promise((resolve, reject) => {
      timeoutId = setTimeout(() => {
        entry.timedOut = true;
        controller.abort();
        reject(new PoiViewportDiscoveryError('Nearby place discovery timed out.', { code: 'TIMEOUT' }));
      }, boundedRequestTimeoutMs);
      metrics.providerRequestsStarted += 1;
      metrics.providerRequestIds.push(requestId);
      Promise.resolve(provider.discover({
        bounds: cell.bounds,
        categories,
        signal: requestSignal,
        forceRefresh,
        requestId,
      }))
        .then(resolve, reject);
    }), controller.signal).then((places) => {
      if (entry.timedOut) {
        throw new PoiViewportDiscoveryError('Nearby place discovery timed out.', { code: 'TIMEOUT' });
      }
      if (controller.signal.aborted) throw createAbortError();
      return storeCachedEntry(key, filterPoisByCategories(places, categories));
    }).catch((error) => {
      if (entry.timedOut) {
        throw new PoiViewportDiscoveryError('Nearby place discovery timed out.', {
          cause: error,
          code: 'TIMEOUT',
        });
      }
      throw error;
    }).finally(() => {
      if (timeoutId !== null) clearTimeout(timeoutId);
      entry.settled = true;
      if (inFlight.get(key) === entry) inFlight.delete(key);
    });

    return entry;
  }

  const routeCache = new Map();
  const routeInFlight = new Map();
  let cachedRoutePoiCount = 0;

  function removeRouteCacheEntry(key) {
    const entry = routeCache.get(key);
    if (!entry) return;
    cachedRoutePoiCount -= entry.places.length;
    routeCache.delete(key);
  }

  function getRouteCacheEntry(key) {
    const entry = routeCache.get(key);
    if (!entry) return null;
    if (entry.expiresAt <= now()) {
      removeRouteCacheEntry(key);
      return null;
    }
    routeCache.delete(key);
    routeCache.set(key, entry);
    return entry;
  }

  function storeRouteCacheEntry(key, places) {
    const limitedPlaces = uniquePlaces(places, 'live').slice(0, boundedFetchedPerCell);
    removeRouteCacheEntry(key);
    if (
      boundedCacheTtlMs === 0
        || boundedCacheMaxCells === 0
        || limitedPlaces.length > boundedCacheMaxPois
    ) return limitedPlaces;

    routeCache.set(key, { places: limitedPlaces, expiresAt: now() + boundedCacheTtlMs });
    cachedRoutePoiCount += limitedPlaces.length;
    const maxRouteEntries = Math.min(16, boundedCacheMaxCells);
    while (routeCache.size > maxRouteEntries || cachedRoutePoiCount > boundedCacheMaxPois) {
      const oldestKey = routeCache.keys().next().value;
      if (oldestKey === undefined) break;
      removeRouteCacheEntry(oldestKey);
    }
    return limitedPlaces;
  }

  function startRouteRequest(key, request, requestId) {
    if (typeof provider.discoverAlongRoute !== 'function') {
      throw new TypeError('The POI provider must implement discoverAlongRoute() for route searches.');
    }
    const controller = new AbortController();
    const entry = {
      controller,
      subscribers: 0,
      settled: false,
      timedOut: false,
      promise: null,
    };
    routeInFlight.set(key, entry);
    entry.onCancel = () => {
      if (routeInFlight.get(key) === entry) routeInFlight.delete(key);
    };
    let timeoutId = null;

    entry.promise = requestQueue.run((requestSignal) => new Promise((resolve, reject) => {
      timeoutId = setTimeout(() => {
        entry.timedOut = true;
        controller.abort();
        reject(new PoiViewportDiscoveryError('Nearby place discovery timed out.', { code: 'TIMEOUT' }));
      }, boundedRequestTimeoutMs);
      Promise.resolve(provider.discoverAlongRoute({
        ...request,
        signal: requestSignal,
        requestId,
      })).then(resolve, reject);
    }), controller.signal).then((places) => {
      if (entry.timedOut) {
        throw new PoiViewportDiscoveryError('Nearby place discovery timed out.', { code: 'TIMEOUT' });
      }
      if (controller.signal.aborted) throw createAbortError();
      return storeRouteCacheEntry(key, places);
    }).catch((error) => {
      if (entry.timedOut) {
        throw new PoiViewportDiscoveryError('Nearby place discovery timed out.', {
          cause: error,
          code: 'TIMEOUT',
        });
      }
      throw error;
    }).finally(() => {
      if (timeoutId !== null) clearTimeout(timeoutId);
      entry.settled = true;
      if (routeInFlight.get(key) === entry) routeInFlight.delete(key);
    });

    return entry;
  }

  async function discoverAlongRoute({
    routeCoordinates,
    corridorMeters,
    categories,
    signal,
    forceRefresh = false,
    requestId: parentRequestId,
  } = {}) {
    if (signal?.aborted) throw createAbortError();
    const normalizedCoordinates = normalizePoiRouteCoordinates(routeCoordinates);
    const selectedCategories = normalizePoiCategories(categories);
    const key = poiRouteRequestKey(selectedCategories, normalizedCoordinates, corridorMeters);
    if (!key) return [];

    const requestId = typeof parentRequestId === 'string'
      && /^[A-Za-z0-9_.:-]{1,64}$/.test(parentRequestId)
      ? parentRequestId
      : `route-discovery-${++nextViewportDiscoveryId}`;
    const cached = getRouteCacheEntry(key);
    if (!forceRefresh && cached) return copyPlaces(cached.places, 'cached');

    let pending = routeInFlight.get(key);
    if (pending?.controller.signal.aborted) {
      if (routeInFlight.get(key) === pending) routeInFlight.delete(key);
      pending = null;
    }
    if (!pending) {
      pending = startRouteRequest(key, {
        routeCoordinates: normalizedCoordinates,
        corridorMeters,
        categories: selectedCategories,
      }, requestId);
    }

    try {
      const places = await subscribeToSharedRequest(pending, signal);
      return copyPlaces(places, 'live');
    } catch (error) {
      if (signal?.aborted || error?.name === 'AbortError') throw createAbortError();
      const stale = getRouteCacheEntry(key);
      if (stale) {
        throw new PoiViewportDiscoveryError('Route-corridor discovery failed; showing cached results.', {
          cause: error,
          code: error?.code ?? null,
          stalePlaces: copyPlaces(stale.places, 'cached'),
          failedCellCount: 1,
        });
      }
      throw error;
    }
  }

  async function discover({
    bounds,
    categories,
    signal,
    forceRefresh = false,
    onProgress,
    requestId: parentRequestId,
  } = {}) {
    if (signal?.aborted) throw createAbortError();
    const normalizedBounds = normalizePoiBounds(bounds);
    const selectedCategories = normalizePoiCategories(categories);
    if (!normalizedBounds || selectedCategories.length === 0 || isBroadPoiZoom(normalizedBounds.zoom)) return [];

    const areaKm2 = poiBoundsAreaKm2(normalizedBounds);
    if (areaKm2 === null || areaKm2 > MAX_POI_SEARCH_AREA_KM2) {
      throw new PoiViewportDiscoveryError(POI_ZOOM_IN_MESSAGE, { code: 'AREA_TOO_LARGE' });
    }

    const plan = poiViewportPlanForBounds(normalizedBounds);
    if (plan.tooMany || plan.cells.length === 0) {
      throw new PoiViewportDiscoveryError(POI_ZOOM_IN_MESSAGE, { code: 'AREA_TOO_LARGE' });
    }

    const startedAt = globalThis.performance?.now?.() ?? Date.now();
    const discoveryRequestId = typeof parentRequestId === 'string'
      && /^[A-Za-z0-9_.:-]{1,64}$/.test(parentRequestId)
      ? parentRequestId
      : `discovery-${++nextViewportDiscoveryId}`;
    const metrics = {
      cacheHits: 0,
      cacheMisses: 0,
      sharedRequests: 0,
      providerRequestsStarted: 0,
      providerRequestIds: [],
    };
    const failures = [];
    let progressivePlaces = [];
    const publishProgress = (places) => {
      progressivePlaces = uniquePlaces([...progressivePlaces, ...places])
        .slice(0, boundedFetchedPerCell);
      if (typeof onProgress === 'function') onProgress(progressivePlaces);
    };
    if (import.meta.env?.DEV) {
      console.debug('[POI] Viewport discovery started', {
        discoveryRequestId,
        viewportDiscoveryInvocations: 1,
        viewportCellsGenerated: plan.cells.length,
        categories: selectedCategories,
        zoom: normalizedBounds.zoom,
      });
    }
    const discoveryController = new AbortController();
    const discoverySignal = discoveryController.signal;
    let timeoutId = null;
    let timedOut = false;
    let timeoutError = null;
    const abortFromCaller = () => discoveryController.abort();
    signal?.addEventListener('abort', abortFromCaller, { once: true });

    const deadline = new Promise((resolve, reject) => {
      timeoutId = setTimeout(() => {
        timedOut = true;
        const timeoutCause = new PoiViewportDiscoveryError('Nearby place discovery timed out.', {
          code: 'TIMEOUT',
        });
        timeoutError = new PoiViewportDiscoveryError('Nearby place discovery timed out.', {
          cause: timeoutCause,
          code: 'TIMEOUT',
          failedCellCount: plan.cells.length - metrics.cacheHits,
        });
        reject(timeoutError);
        discoveryController.abort(timeoutError);
        if (import.meta.env?.DEV) {
          console.warn('[POI] Viewport discovery timed out', {
            discoveryRequestId,
            requestedCells: plan.cells.length,
            frontendBackendRequestsStarted: metrics.providerRequestsStarted,
            expectedGeoapifyApiCalls: metrics.providerRequestsStarted,
            providerRequestIds: metrics.providerRequestIds,
            cacheHits: metrics.cacheHits,
            cacheMisses: metrics.cacheMisses,
            sharedRequests: metrics.sharedRequests,
            frontendDeadlineExpired: true,
            deadlineMs: boundedRequestTimeoutMs,
            elapsedMs: Number(((globalThis.performance?.now?.() ?? Date.now()) - startedAt).toFixed(2)),
          });
        }
      }, boundedRequestTimeoutMs);
    });
    if (signal?.aborted) abortFromCaller();

    try {
      const cellResponses = await Promise.race([
        Promise.all(plan.cells.map(async (cell, queryIndex) => {
          const key = `${selectedCategories.join(',')}|${cell.key}`;
          const cached = getCachedEntry(key);
          if (!forceRefresh && cached) {
            metrics.cacheHits += 1;
            const cachedPlaces = copyPlaces(cached.places, 'cached');
            publishProgress(cachedPlaces);
            return cachedPlaces;
          }

          let pending = inFlight.get(key);
          if (pending?.controller.signal.aborted) {
            if (inFlight.get(key) === pending) inFlight.delete(key);
            pending = null;
          }
          if (!pending) {
            metrics.cacheMisses += 1;
            pending = startCellRequest(
              key,
              cell,
              selectedCategories,
              forceRefresh,
              metrics,
              `${discoveryRequestId}-${queryIndex + 1}`,
            );
          } else {
            metrics.sharedRequests += 1;
          }

          try {
            const places = await subscribeToSharedRequest(pending, discoverySignal);
            const livePlaces = copyPlaces(places, 'live');
            publishProgress(livePlaces);
            return livePlaces;
          } catch (error) {
            if (discoverySignal.aborted || error?.name === 'AbortError') throw error;
            failures.push(error);
            const stale = getCachedEntry(key);
            if (Array.isArray(error?.stalePlaces) && error.stalePlaces.length > 0) {
              const stalePlaces = copyPlaces(error.stalePlaces, 'cached');
              publishProgress(stalePlaces);
              return stalePlaces;
            }
            const stalePlaces = stale ? copyPlaces(stale.places, 'cached') : [];
            if (stalePlaces.length > 0) publishProgress(stalePlaces);
            return stalePlaces;
          }
        })),
        deadline,
      ]);

      const places = uniquePlaces(cellResponses.flat()).slice(0, boundedFetchedPerCell);
      const elapsedMs = (globalThis.performance?.now?.() ?? Date.now()) - startedAt;
      if (import.meta.env?.DEV) {
        console.debug('[POI] Viewport discovery settled', {
          discoveryRequestId,
          viewportDiscoveryInvocations: 1,
          viewportCellsGenerated: plan.cells.length,
          frontendBackendRequestsStarted: metrics.providerRequestsStarted,
          expectedGeoapifyApiCalls: metrics.providerRequestsStarted,
          providerRequestIds: metrics.providerRequestIds,
          cacheHits: metrics.cacheHits,
          cacheMisses: metrics.cacheMisses,
          sharedRequests: metrics.sharedRequests,
          returnedPois: places.length,
          failedCells: failures.length,
          elapsedMs: Number(elapsedMs.toFixed(2)),
          measurement: 'Viewport wall time including provider requests; not render or paint time',
        });
      }

      if (failures.length > 0) {
        throw new PoiViewportDiscoveryError('Some nearby place cells could not be loaded.', {
          cause: failures[0],
          failedCellCount: failures.length,
          stalePlaces: places,
        });
      }
      return places;
    } catch (error) {
      if (timedOut) throw timeoutError ?? error;
      if (signal?.aborted || discoverySignal.aborted) throw createAbortError();
      throw error;
    } finally {
      if (timeoutId !== null) clearTimeout(timeoutId);
      signal?.removeEventListener('abort', abortFromCaller);
    }
  }

  return Object.freeze({
    discover,
    discoverAlongRoute,
    getCacheStats() {
      return { cells: cache.size, pois: cachedPoiCount, inFlight: inFlight.size };
    },
  });
}

const geoapifyProvider = createGeoapifyPoiProvider({
  resultLimit: RESOURCE_BUDGETS.poi.fetchedPerCell,
});

export const poiDiscoveryService = createPoiDiscoveryService(geoapifyProvider);
