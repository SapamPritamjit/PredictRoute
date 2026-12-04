import {
  MAX_POI_SEARCH_AREA_KM2,
  normalizePoiBounds,
  normalizePoiCategories,
  isBroadPoiZoom,
  POI_ZOOM_IN_MESSAGE,
  poiBoundsAreaKm2,
  poiDiscoveryKey,
} from './poiDiscovery.js';
import { RESOURCE_BUDGETS } from './resourceBudgets.js';

export const OVERPASS_ENDPOINT = 'https://overpass-api.de/api/interpreter';
export const OVERPASS_FALLBACK_ENDPOINT = 'https://overpass.private.coffee/api/interpreter';
export const MAX_DISCOVERY_TIME_MS = RESOURCE_BUDGETS.poi.requestTimeoutMs;
export const DEFAULT_MAX_POI_RESULTS = RESOURCE_BUDGETS.poi.fetchedPerCell;
const CACHE_TTL_MS = RESOURCE_BUDGETS.poi.cacheTtlMs;
const MAX_CACHE_ENTRIES = RESOURCE_BUDGETS.poi.providerCacheEntries;
const MAX_RETRIES = RESOURCE_BUDGETS.poi.retryCount;
const RETRY_BASE_DELAY_MS = RESOURCE_BUDGETS.poi.retryBaseDelayMs;
const MAX_RETRY_DELAY_MS = RESOURCE_BUDGETS.poi.retryMaxDelayMs;
const OVERPASS_QUERY_TIMEOUT_SECONDS = RESOURCE_BUDGETS.poi.overpassQueryTimeoutSeconds;
const RETRYABLE_STATUSES = new Set([429]);
const GATEWAY_FAILURE_STATUSES = new Set([502, 503, 504]);

const CATEGORY_FILTERS = {
  shops: ['["shop"]'],
  hospitals: ['["amenity"="hospital"]', '["healthcare"="hospital"]'],
  markets: ['["amenity"="marketplace"]', '["shop"="market"]'],
  parking: ['["amenity"="parking"]'],
};

export class PoiDiscoveryError extends Error {
  constructor(message, options = {}) {
    super(message, options);
    this.name = 'PoiDiscoveryError';
    this.status = options.status ?? null;
    this.retryAfterMs = options.retryAfterMs ?? null;
    this.networkFailure = options.networkFailure ?? false;
    this.providerFailure = options.providerFailure ?? false;
    this.code = options.code ?? null;
    this.stalePlaces = options.stalePlaces;
  }
}

function selectedCategories(categories) {
  return normalizePoiCategories(categories);
}

function queryBoxes(bounds) {
  if (bounds.west <= bounds.east) return [[bounds.south, bounds.west, bounds.north, bounds.east]];
  return [
    [bounds.south, bounds.west, bounds.north, 180],
    [bounds.south, -180, bounds.north, bounds.east],
  ];
}


export function buildOverpassQuery(bounds, categories, maxResults = DEFAULT_MAX_POI_RESULTS) {
  const normalizedBounds = normalizePoiBounds(bounds);
  const categoriesToSearch = selectedCategories(categories);
  if (!normalizedBounds || categoriesToSearch.length === 0) {
    throw new PoiDiscoveryError('A valid map area and at least one place category are required.');
  }
  const areaKm2 = poiBoundsAreaKm2(normalizedBounds);
  if (
    isBroadPoiZoom(normalizedBounds.zoom)
      || areaKm2 === null
      || areaKm2 > MAX_POI_SEARCH_AREA_KM2
  ) {
    throw new PoiDiscoveryError(POI_ZOOM_IN_MESSAGE, { code: 'AREA_TOO_LARGE' });
  }
  const resultLimit = Number.isFinite(maxResults)
    ? Math.min(DEFAULT_MAX_POI_RESULTS, Math.max(0, Math.floor(maxResults)))
    : DEFAULT_MAX_POI_RESULTS;
  const selectors = categoriesToSearch.flatMap((category) => (
    CATEGORY_FILTERS[category].flatMap((tagFilter) => (
      queryBoxes(normalizedBounds).map((box) => `nwr${tagFilter}(${box.join(',')});`)
    ))
  ));
  return `[out:json][timeout:${OVERPASS_QUERY_TIMEOUT_SECONDS}];(${selectors.join('')});out center tags qt ${resultLimit};`;
}

function categoryFromTags(tags) {
  if (tags.amenity === 'hospital' || tags.healthcare === 'hospital') return 'hospitals';
  if (tags.amenity === 'parking') return 'parking';
  if (tags.amenity === 'marketplace' || tags.shop === 'market') return 'markets';
  if (typeof tags.shop === 'string' && tags.shop.trim()) return 'shops';
  return null;
}

function imageUrlFromTags(tags) {
  if (typeof tags.image !== 'string') return null;
  try {
    const imageUrl = new URL(tags.image);
    return imageUrl.protocol === 'http:' || imageUrl.protocol === 'https:'
      ? imageUrl.href
      : null;
  } catch {
    return null;
  }
}

function addressFromTags(tags) {
  const addressParts = [
    tags['addr:housenumber'],
    tags['addr:street'],
    tags['addr:place'],
    tags['addr:suburb'],
    tags['addr:city'],
    tags['addr:postcode'],
  ].filter((part) => typeof part === 'string' && part.trim());
  const uniqueParts = [...new Set(addressParts.map((part) => part.trim()))];
  return typeof tags['addr:full'] === 'string' && tags['addr:full'].trim()
    ? tags['addr:full'].trim()
    : uniqueParts.length > 0 ? uniqueParts.join(', ') : null;
}

export function normalizeOverpassElement(element, categories = Object.keys(CATEGORY_FILTERS)) {
  if (!element || !['node', 'way', 'relation'].includes(element.type)) return null;
  if (!Number.isSafeInteger(element.id) || element.id < 0) return null;
  if (!element.tags || typeof element.tags !== 'object' || Array.isArray(element.tags)) return null;

  const name = typeof element.tags.name === 'string' ? element.tags.name.trim() : '';
  const category = categoryFromTags(element.tags);
  const osmValue = [element.tags.shop, element.tags.amenity, element.tags.healthcare]
    .find((value) => typeof value === 'string' && value.trim()) ?? null;
  const point = Number.isFinite(element.lat) && Number.isFinite(element.lon)
    ? { latitude: element.lat, longitude: element.lon }
    : element.center && {
      latitude: element.center.lat,
      longitude: element.center.lon,
    };
  if (
    !name
      || !category
      || !selectedCategories(categories).includes(category)
      || !Number.isFinite(point?.latitude)
      || !Number.isFinite(point?.longitude)
      || point.latitude < -90
      || point.latitude > 90
      || point.longitude < -180
      || point.longitude > 180
  ) {
    return null;
  }

  return {
    id: `osm-${element.type}-${element.id}`,
    name,
    category,
    latitude: point.latitude,
    longitude: point.longitude,
    position: [point.latitude, point.longitude],
    address: addressFromTags(element.tags),
    photoUrl: imageUrlFromTags(element.tags),
    source: 'openstreetmap',
    osmType: element.type,
    osmId: element.id,
    osmValue,
  };
}

function copyPlaces(places, discoveryStatus = 'cached') {
  return places.map((place) => ({
    ...place,
    position: [...place.position],
    discoveryStatus,
  }));
}

function retryAfterDelay(response, now) {
  const value = response.headers?.get?.('Retry-After')?.trim();
  if (!value) return null;

  const seconds = Number(value);
  if (Number.isFinite(seconds) && seconds >= 0) return seconds * 1000;

  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) ? Math.max(0, timestamp - now()) : null;
}

function createAbortError() {
  const error = new Error('The operation was aborted.');
  error.name = 'AbortError';
  return error;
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
        if (release()) resolve(copyPlaces(places, 'live'));
      },
      (error) => {
        if (release()) reject(error);
      },
    );
  });
}

function createTimeoutError() {
  return new PoiDiscoveryError('OpenStreetMap discovery exceeded its time limit.', {
    code: 'TIMEOUT',
    networkFailure: true,
    providerFailure: true,
  });
}

function runWithDiscoveryDeadline(task, parentSignal, timeoutMs) {
  if (parentSignal?.aborted) return Promise.reject(createAbortError());

  const controller = new AbortController();
  let timeoutId;
  let abortFromParent;
  let rejectControl;
  let controlSettled = false;
  const control = new Promise((resolve, reject) => {
    rejectControl = (error) => {
      if (controlSettled) return;
      controlSettled = true;
      reject(error);
    };
  });

  abortFromParent = () => {
    const error = createAbortError();
    rejectControl(error);
    controller.abort(error);
  };
  parentSignal?.addEventListener('abort', abortFromParent, { once: true });
  timeoutId = setTimeout(() => {
    const error = createTimeoutError();
    rejectControl(error);
    controller.abort(error);
  }, timeoutMs);
  if (parentSignal?.aborted) abortFromParent();

  let request;
  try {
    request = Promise.resolve(task(controller.signal));
  } catch (error) {
    request = Promise.reject(error);
  }
  return Promise.race([request, control]).finally(() => {
    clearTimeout(timeoutId);
    parentSignal?.removeEventListener('abort', abortFromParent);
  });
}

async function waitForRetry(delayMs, signal) {
  if (signal?.aborted) throw createAbortError();
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', abort);
      resolve();
    }, delayMs);
    const abort = () => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
      reject(createAbortError());
    };
    signal?.addEventListener('abort', abort, { once: true });
  });
}

async function fetchOverpassData(endpoint, query, {
  fetchImpl,
  signal,
  now,
  maxRetries,
  retryBaseDelayMs,
  maxRetryDelayMs,
  sleep,
}) {
  const requestUrl = new URL(endpoint);
  requestUrl.searchParams.set('data', query);

  for (let attempt = 0; attempt <= maxRetries; attempt += 1) {
    if (signal?.aborted) throw createAbortError();

    let response;
    try {
      response = await fetchImpl(requestUrl.toString(), {
        method: 'GET',
        headers: { Accept: 'application/json' },
        signal,
        referrerPolicy: 'strict-origin-when-cross-origin',
      });
    } catch (error) {
      if (signal?.aborted || error?.name === 'AbortError') throw error;
      throw new PoiDiscoveryError(
        'Could not reach the OpenStreetMap Overpass service.',
        {
          cause: error,
          code: error?.name === 'TimeoutError' ? 'TIMEOUT' : null,
          networkFailure: true,
          providerFailure: true,
        },
      );
    }

    const status = Number(response?.status);
    if (!response?.ok || !Number.isInteger(status) || status < 200 || status >= 300) {
      const retryAfterMs = status === 429 ? retryAfterDelay(response, now) : null;
      const message = status === 429
        ? `OpenStreetMap is rate-limiting nearby searches (HTTP 429). Wait before retrying${retryAfterMs === null ? '' : `; retry after about ${Math.ceil(retryAfterMs / 1000)} seconds`}.`
        : `OpenStreetMap place discovery failed (HTTP ${Number.isInteger(status) ? status : 'unknown'}).`;
      const error = new PoiDiscoveryError(message, {
        status: Number.isInteger(status) ? status : null,
        retryAfterMs,
        providerFailure: true,
      });
      if (!RETRYABLE_STATUSES.has(status) || attempt === maxRetries) throw error;

      const exponentialDelay = Math.min(maxRetryDelayMs, retryBaseDelayMs * (2 ** attempt));
      const delayMs = retryAfterMs ?? exponentialDelay;
      if (delayMs > maxRetryDelayMs) throw error;
      await sleep(delayMs, signal);
      continue;
    }

    const contentType = response.headers?.get?.('content-type')?.split(';', 1)[0].trim().toLowerCase();
    if (contentType !== 'application/json' && !contentType?.endsWith('+json')) {
      throw new PoiDiscoveryError('OpenStreetMap returned a non-JSON POI response.', {
        providerFailure: true,
        code: 'INVALID_RESPONSE',
      });
    }

    let rawBody;
    try {
      rawBody = await response.text();
    } catch (error) {
      if (signal?.aborted || error?.name === 'AbortError') throw error;
      throw new PoiDiscoveryError('Could not read the OpenStreetMap POI response.', {
        cause: error,
        networkFailure: true,
        providerFailure: true,
      });
    }

    let payload;
    try {
      payload = JSON.parse(rawBody);
    } catch (error) {
      throw new PoiDiscoveryError('OpenStreetMap returned invalid JSON for POI discovery.', {
        cause: error,
        providerFailure: true,
        code: 'INVALID_RESPONSE',
      });
    }
    if (!Array.isArray(payload?.elements)) {
      throw new PoiDiscoveryError('OpenStreetMap returned POI data in an unexpected format.', {
        providerFailure: true,
        code: 'INVALID_RESPONSE',
      });
    }
    return payload;
  }

  throw new PoiDiscoveryError('OpenStreetMap place discovery failed.', { providerFailure: true });
}

export function createOverpassPoiProvider({
  endpoint = OVERPASS_ENDPOINT,
  fallbackEndpoint = OVERPASS_FALLBACK_ENDPOINT,
  fetchImpl = globalThis.fetch,
  now = Date.now,
  cacheTtlMs = CACHE_TTL_MS,
  maxCacheEntries = MAX_CACHE_ENTRIES,
  maxRetries = MAX_RETRIES,
  retryBaseDelayMs = RETRY_BASE_DELAY_MS,
  maxRetryDelayMs = MAX_RETRY_DELAY_MS,
  maxDiscoveryTimeMs = MAX_DISCOVERY_TIME_MS,
  maxResults = DEFAULT_MAX_POI_RESULTS,
  sleep = waitForRetry,
} = {}) {
  const cache = new Map();
  const inFlight = new Map();
  const boundedMaxRetries = Number.isFinite(maxRetries)
    ? Math.min(MAX_RETRIES, Math.max(0, Math.floor(maxRetries)))
    : MAX_RETRIES;
  const boundedMaxRetryDelayMs = Number.isFinite(maxRetryDelayMs)
    ? Math.min(MAX_RETRY_DELAY_MS, Math.max(0, maxRetryDelayMs))
    : MAX_RETRY_DELAY_MS;
  const boundedRetryBaseDelayMs = Number.isFinite(retryBaseDelayMs)
    ? Math.min(boundedMaxRetryDelayMs, Math.max(0, retryBaseDelayMs))
    : Math.min(RETRY_BASE_DELAY_MS, boundedMaxRetryDelayMs);
  const boundedDiscoveryTimeMs = Number.isFinite(maxDiscoveryTimeMs)
    ? Math.min(MAX_DISCOVERY_TIME_MS, Math.max(1, maxDiscoveryTimeMs))
    : MAX_DISCOVERY_TIME_MS;
  const boundedMaxResults = Number.isFinite(maxResults)
    ? Math.min(DEFAULT_MAX_POI_RESULTS, Math.max(0, Math.floor(maxResults)))
    : DEFAULT_MAX_POI_RESULTS;

  return {
    async discover({ bounds, categories, signal, forceRefresh = false }) {
      if (signal?.aborted) throw createAbortError();
      const normalizedBounds = normalizePoiBounds(bounds);
      const categoriesToSearch = selectedCategories(categories);
      if (!normalizedBounds || categoriesToSearch.length === 0 || isBroadPoiZoom(normalizedBounds.zoom)) return [];

      const queryAreaKm2 = poiBoundsAreaKm2(normalizedBounds);
      if (queryAreaKm2 === null || queryAreaKm2 > MAX_POI_SEARCH_AREA_KM2) {
        throw new PoiDiscoveryError(POI_ZOOM_IN_MESSAGE, { code: 'AREA_TOO_LARGE' });
      }

      const key = poiDiscoveryKey(categoriesToSearch, normalizedBounds);
      const cachedEntry = cache.get(key);
      const cached = cachedEntry?.expiresAt > now() ? cachedEntry : null;
      if (cachedEntry && !cached) cache.delete(key);
      if (!forceRefresh && cached && cached.expiresAt > now()) {
        cache.delete(key);
        cache.set(key, cached);
        return copyPlaces(cached.places, 'cached');
      }

      let pending = inFlight.get(key);
      if (pending?.controller.signal.aborted) {
        if (inFlight.get(key) === pending) inFlight.delete(key);
        pending = null;
      }
      if (pending) return subscribeToSharedRequest(pending, signal);

      const query = buildOverpassQuery(normalizedBounds, categoriesToSearch, boundedMaxResults);
      const requestController = new AbortController();
      const requestEntry = {
        controller: requestController,
        subscribers: 0,
        settled: false,
        promise: null,
      };
      inFlight.set(key, requestEntry);
      requestEntry.onCancel = () => {
        if (inFlight.get(key) === requestEntry) inFlight.delete(key);
      };
      requestEntry.promise = (async () => {
        try {
          const payload = await runWithDiscoveryDeadline(async (requestSignal) => {
            try {
              return await fetchOverpassData(endpoint, query, {
                fetchImpl,
                signal: requestSignal,
                now,
                maxRetries: boundedMaxRetries,
                retryBaseDelayMs: boundedRetryBaseDelayMs,
                maxRetryDelayMs: boundedMaxRetryDelayMs,
                sleep,
              });
            } catch (primaryError) {
              const shouldUseFallback = fallbackEndpoint
                && fallbackEndpoint !== endpoint
                && !requestSignal.aborted
                && primaryError?.name !== 'AbortError'
                && (
                  primaryError.networkFailure
                  || GATEWAY_FAILURE_STATUSES.has(primaryError.status)
                  || primaryError.code === 'INVALID_RESPONSE'
                );
              if (!shouldUseFallback) throw primaryError;

              try {
                return await fetchOverpassData(fallbackEndpoint, query, {
                  fetchImpl,
                  signal: requestSignal,
                  now,
                  maxRetries: 0,
                  retryBaseDelayMs: boundedRetryBaseDelayMs,
                  maxRetryDelayMs: boundedMaxRetryDelayMs,
                  sleep,
                });
              } catch (fallbackError) {
                if (requestSignal.aborted || fallbackError?.name === 'AbortError') throw fallbackError;
                throw new PoiDiscoveryError(
                  'OpenStreetMap discovery failed on both Overpass endpoints.',
                  {
                    cause: fallbackError,
                    status: fallbackError.status,
                    retryAfterMs: fallbackError.retryAfterMs,
                    networkFailure: fallbackError.networkFailure,
                    providerFailure: true,
                    code: fallbackError.code,
                  },
                );
              }
            }
          }, requestController.signal, boundedDiscoveryTimeMs);

          const requested = new Set(categoriesToSearch);
          const uniquePlaces = new Map();
          for (const element of payload.elements) {
            if (uniquePlaces.size >= boundedMaxResults) break;
            const place = normalizeOverpassElement(element, categoriesToSearch);
            if (place && requested.has(place.category)) uniquePlaces.set(place.id, place);
          }
          const places = [...uniquePlaces.values()];
          if (import.meta.env?.DEV) {
            console.debug('[POI] Overpass response', {
              categories: categoriesToSearch,
              bounds: normalizedBounds,
              returnedElements: payload.elements.length,
              acceptedNamedPois: places.length,
              rejectedElements: payload.elements.length - places.length,
            });
          }
          cache.set(key, { expiresAt: now() + cacheTtlMs, places });
          while (cache.size > maxCacheEntries) cache.delete(cache.keys().next().value);
          return places;
        } catch (error) {
          if (cached && error instanceof PoiDiscoveryError) {
            error.stalePlaces = copyPlaces(cached.places, 'cached');
          }
          throw error;
        } finally {
          requestEntry.settled = true;
          if (inFlight.get(key) === requestEntry) inFlight.delete(key);
        }
      })();
      return subscribeToSharedRequest(requestEntry, signal);
    },
  };
}
