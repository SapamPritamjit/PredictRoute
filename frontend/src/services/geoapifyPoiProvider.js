import {
  normalizePoiBounds,
  normalizePoiCategories,
  normalizePoiRouteCoordinates,
} from './poiDiscovery.js';
import { RESOURCE_BUDGETS } from './resourceBudgets.js';

const API_ENDPOINT = '/api/pois';
const MAX_RESULT_LIMIT = 500;
let nextRequestId = 0;

export function sanitizePoiRequestUrl(requestUrl) {
  try {
    const isRelative = !/^[a-z][a-z\d+.-]*:/i.test(requestUrl);
    const url = new URL(requestUrl, 'http://localhost');
    url.username = '';
    url.password = '';
    for (const key of [...url.searchParams.keys()]) {
      if (/(key|token|secret|credential|authorization|signature)/i.test(key)) {
        url.searchParams.set(key, '[redacted]');
      }
    }
    return isRelative ? `${url.pathname}${url.search}` : url.toString();
  } catch {
    return String(requestUrl).replace(/([?&][^=]*(?:key|token|secret)[^=]*=)[^&]*/gi, '$1[redacted]');
  }
}

function abortError() {
  const error = new Error('The operation was aborted.');
  error.name = 'AbortError';
  return error;
}

function createProviderError(message, { status = null, code = 'PROVIDER_FAILURE' } = {}) {
  const error = new Error(message);
  error.name = 'GeoapifyPoiProviderError';
  error.status = status;
  error.code = code;
  error.providerFailure = true;
  return error;
}

function providerErrorMessage(status, detail) {
  if (typeof detail === 'string') {
    const safeMessages = [
      /^Geoapify Places authentication failed \(HTTP (401|403)\)\.$/,
      /^Geoapify Places rate limit reached \(HTTP 429\)\.$/,
      /^Geoapify Places server error \(HTTP 5\d\d\)\.$/,
      /^Geoapify Places request failed \(HTTP \d{3}\)\.$/,
      /^Geoapify Places request timed out\.$/,
      /^Could not reach the Geoapify Places service\.$/,
      /^Geoapify Places API key is not configured\.$/,
    ];
    if (safeMessages.some((pattern) => pattern.test(detail))) return detail;
  }
  if (status === 429) return 'Geoapify Places rate limit reached (HTTP 429).';
  if (status === 504) return 'Geoapify Places request timed out.';
  if (status === 503) return 'Geoapify Places is unavailable. Check the backend configuration and try again.';
  if (status === 502) return 'Geoapify Places provider request failed.';
  return `Nearby place discovery failed (HTTP ${status}).`;
}

function validPlace(place, selectedCategories) {
  return Boolean(
    place
      && typeof place.id === 'string'
      && place.id.trim()
      && typeof place.name === 'string'
      && place.name.trim()
      && selectedCategories.includes(place.category)
      && Number.isFinite(place.latitude)
      && place.latitude >= -90
      && place.latitude <= 90
      && Number.isFinite(place.longitude)
      && place.longitude >= -180
      && place.longitude <= 180
      && Array.isArray(place.position)
      && place.position.length === 2
      && place.position[0] === place.latitude
      && place.position[1] === place.longitude,
  );
}

export function createGeoapifyPoiProvider({
  fetchImpl = globalThis.fetch,
  endpoint = API_ENDPOINT,
  routeEndpoint = `${endpoint.replace(/\/$/, '')}/route`,
  resultLimit = RESOURCE_BUDGETS.poi.fetchedPerCell,
} = {}) {
  if (typeof fetchImpl !== 'function') throw new TypeError('A fetch implementation is required.');
  const boundedLimit = Number.isFinite(resultLimit)
    ? Math.max(1, Math.min(MAX_RESULT_LIMIT, Math.floor(resultLimit)))
    : RESOURCE_BUDGETS.poi.fetchedPerCell;

  async function discover({ bounds, categories, signal, requestId: suppliedRequestId } = {}) {
    if (signal?.aborted) throw abortError();
    const normalizedBounds = normalizePoiBounds(bounds);
    const selectedCategories = normalizePoiCategories(categories);
    if (!normalizedBounds || selectedCategories.length === 0) return [];

    const params = new URLSearchParams({
      categories: selectedCategories.join(','),
      bbox: [
        normalizedBounds.west,
        normalizedBounds.south,
        normalizedBounds.east,
        normalizedBounds.north,
      ].join(','),
      limit: String(boundedLimit),
    });
    const url = new URL(endpoint, 'http://localhost');
    for (const [key, value] of params) url.searchParams.set(key, value);
    const fetchUrl = /^[a-z][a-z\d+.-]*:/i.test(endpoint)
      ? url.toString()
      : `${url.pathname}${url.search}`;
    const diagnosticUrl = sanitizePoiRequestUrl(fetchUrl);
    const requestId = ++nextRequestId;
    const traceId = typeof suppliedRequestId === 'string'
      && /^[A-Za-z0-9_.:-]{1,80}$/.test(suppliedRequestId)
      ? suppliedRequestId
      : `poi-${requestId}`;
    const startedAt = globalThis.performance?.now?.() ?? Date.now();
    const complete = ({
      status,
      featureCount = null,
      responseFeatureCount = null,
      jsonParseMs = null,
      validationMs = null,
      errorReason = null,
      cancelled = false,
    }) => {
      if (!import.meta.env?.DEV) return;
      const elapsedMs = (globalThis.performance?.now?.() ?? Date.now()) - startedAt;
      const details = {
        requestId,
        traceId,
        frontendBackendRequests: 1,
        url: diagnosticUrl,
        selectedCategories,
        zoom: normalizedBounds.zoom,
        status,
        featureCount,
        responseFeatureCount,
        jsonParseMs: jsonParseMs === null ? null : Number(jsonParseMs.toFixed(2)),
        validationMs: validationMs === null ? null : Number(validationMs.toFixed(2)),
        elapsedMs: Number(elapsedMs.toFixed(2)),
        cancelled,
        errorReason,
      };
      console.debug('[POI] Request completed', details);
      if (errorReason) console.warn('[POI] Request failed', details);
      if (cancelled) console.debug('[POI] Request cancelled', details);
    };

    if (import.meta.env?.DEV) {
      console.debug('[POI] Request started', {
        requestId,
        traceId,
        frontendBackendRequests: 1,
        url: diagnosticUrl,
        selectedCategories,
        zoom: normalizedBounds.zoom,
      });
    }

    let response;
    try {
      response = await fetchImpl(fetchUrl, {
        method: 'GET',
        headers: {
          Accept: 'application/json',
          'X-POI-Request-ID': traceId,
        },
        signal,
      });
    } catch (error) {
      const cancelled = error?.name === 'AbortError' || signal?.aborted;
      complete({
        status: null,
        cancelled,
        errorReason: cancelled ? null : 'network failure reaching the backend',
      });
      if (cancelled) throw abortError();
      throw createProviderError('Could not reach Geoapify Places through the backend.', {
        code: 'NETWORK',
      });
    }

    let payload;
    const jsonParseStartedAt = globalThis.performance?.now?.() ?? Date.now();
    let jsonParseMs = null;
    try {
      payload = await response.json();
      jsonParseMs = (globalThis.performance?.now?.() ?? Date.now()) - jsonParseStartedAt;
    } catch (error) {
      jsonParseMs = (globalThis.performance?.now?.() ?? Date.now()) - jsonParseStartedAt;
      const cancelled = error?.name === 'AbortError' || signal?.aborted;
      complete({
        status: response.status,
        jsonParseMs,
        cancelled,
        errorReason: cancelled ? null : response.ok ? 'invalid response body' : 'HTTP error response body unavailable',
      });
      if (cancelled) throw abortError();
      if (!response.ok) {
        throw createProviderError(providerErrorMessage(response.status), {
          status: response.status,
          code: response.status === 429 ? 'RATE_LIMIT' : 'HTTP_ERROR',
        });
      }
      throw createProviderError('Geoapify Places returned an invalid response.', {
        status: response.status,
        code: 'INVALID_RESPONSE',
      });
    }

    if (!response.ok) {
      const message = providerErrorMessage(response.status, payload?.detail);
      const code = response.status === 429
        ? 'RATE_LIMIT'
        : response.status === 504
          ? 'TIMEOUT'
          : response.status === 503
            ? 'SERVICE_UNAVAILABLE'
            : 'HTTP_ERROR';
      complete({
        status: response.status,
        responseFeatureCount: Array.isArray(payload?.results) ? payload.results.length : null,
        jsonParseMs,
        errorReason: code,
      });
      throw createProviderError(message, { status: response.status, code });
    }

    if (!payload || typeof payload !== 'object' || !Array.isArray(payload.results)) {
      complete({ status: response.status, jsonParseMs, errorReason: 'invalid response payload' });
      throw createProviderError('Geoapify Places returned an invalid response.', {
        status: response.status,
        code: 'INVALID_RESPONSE',
      });
    }
    const validationStartedAt = globalThis.performance?.now?.() ?? Date.now();
    const results = payload.results.filter((place) => validPlace(place, selectedCategories));
    const validationMs = (globalThis.performance?.now?.() ?? Date.now()) - validationStartedAt;
    complete({
      status: response.status,
      featureCount: results.length,
      responseFeatureCount: payload.results.length,
      jsonParseMs,
      validationMs,
    });
    return results;
  }

  async function discoverAlongRoute({
    routeCoordinates,
    corridorMeters = RESOURCE_BUDGETS.poi.routeCorridorMeters,
    categories,
    signal,
    requestId: suppliedRequestId,
  } = {}) {
    if (signal?.aborted) throw abortError();
    const normalizedCoordinates = normalizePoiRouteCoordinates(routeCoordinates);
    const selectedCategories = normalizePoiCategories(categories);
    if (
      !normalizedCoordinates
        || selectedCategories.length === 0
        || !Number.isFinite(corridorMeters)
        || corridorMeters <= 0
        || corridorMeters > 100_000
    ) return [];

    const params = new URLSearchParams({ limit: String(boundedLimit) });
    const url = new URL(routeEndpoint, 'http://localhost');
    for (const [key, value] of params) url.searchParams.set(key, value);
    const fetchUrl = /^[a-z][a-z\d+.-]*:/i.test(routeEndpoint)
      ? url.toString()
      : `${url.pathname}${url.search}`;
    const diagnosticUrl = sanitizePoiRequestUrl(fetchUrl);
    const requestId = ++nextRequestId;
    const traceId = typeof suppliedRequestId === 'string'
      && /^[A-Za-z0-9_.:-]{1,80}$/.test(suppliedRequestId)
      ? suppliedRequestId
      : `poi-${requestId}`;
    const startedAt = globalThis.performance?.now?.() ?? Date.now();
    const complete = ({ status, featureCount = null, responseFeatureCount = null, errorReason = null, cancelled = false }) => {
      if (!import.meta.env?.DEV) return;
      const elapsedMs = (globalThis.performance?.now?.() ?? Date.now()) - startedAt;
      const details = {
        requestId,
        traceId,
        frontendBackendRequests: 1,
        url: diagnosticUrl,
        selectedCategories,
        routeVertices: normalizedCoordinates.length,
        corridorMeters,
        status,
        featureCount,
        responseFeatureCount,
        elapsedMs: Number(elapsedMs.toFixed(2)),
        cancelled,
        errorReason,
      };
      console.debug('[POI] Route-corridor request completed', details);
      if (errorReason) console.warn('[POI] Route-corridor request failed', details);
      if (cancelled) console.debug('[POI] Route-corridor request cancelled', details);
    };

    if (import.meta.env?.DEV) {
      console.debug('[POI] Route-corridor request started', {
        requestId,
        traceId,
        frontendBackendRequests: 1,
        url: diagnosticUrl,
        selectedCategories,
        routeVertices: normalizedCoordinates.length,
        corridorMeters,
      });
    }

    let response;
    try {
      response = await fetchImpl(fetchUrl, {
        method: 'POST',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
          'X-POI-Request-ID': traceId,
        },
        body: JSON.stringify({
          categories: selectedCategories,
          route_geometry: {
            type: 'LineString',
            coordinates: normalizedCoordinates.map(([latitude, longitude]) => [longitude, latitude]),
          },
          corridor_meters: corridorMeters,
          limit: boundedLimit,
        }),
        signal,
      });
    } catch (error) {
      const cancelled = error?.name === 'AbortError' || signal?.aborted;
      complete({ status: null, cancelled, errorReason: cancelled ? null : 'network failure reaching the backend' });
      if (cancelled) throw abortError();
      throw createProviderError('Could not reach Geoapify Places through the backend.', { code: 'NETWORK' });
    }

    let payload;
    try {
      payload = await response.json();
    } catch (error) {
      const cancelled = error?.name === 'AbortError' || signal?.aborted;
      complete({ status: response.status, cancelled, errorReason: cancelled ? null : 'invalid response body' });
      if (cancelled) throw abortError();
      if (!response.ok) {
        throw createProviderError(providerErrorMessage(response.status), {
          status: response.status,
          code: response.status === 429 ? 'RATE_LIMIT' : 'HTTP_ERROR',
        });
      }
      throw createProviderError('Geoapify Places returned an invalid response.', {
        status: response.status,
        code: 'INVALID_RESPONSE',
      });
    }

    if (signal?.aborted) {
      complete({ status: response.status, cancelled: true });
      throw abortError();
    }
    if (!response.ok) {
      const message = providerErrorMessage(response.status, payload?.detail);
      const code = response.status === 429
        ? 'RATE_LIMIT'
        : response.status === 504
          ? 'TIMEOUT'
          : response.status === 503
            ? 'SERVICE_UNAVAILABLE'
            : 'HTTP_ERROR';
      complete({
        status: response.status,
        responseFeatureCount: Array.isArray(payload?.results) ? payload.results.length : null,
        errorReason: code,
      });
      throw createProviderError(message, { status: response.status, code });
    }
    if (!payload || typeof payload !== 'object' || !Array.isArray(payload.results)) {
      complete({ status: response.status, errorReason: 'invalid response payload' });
      throw createProviderError('Geoapify Places returned an invalid response.', {
        status: response.status,
        code: 'INVALID_RESPONSE',
      });
    }
    const results = payload.results.filter((place) => validPlace(place, selectedCategories));
    complete({
      status: response.status,
      featureCount: results.length,
      responseFeatureCount: payload.results.length,
    });
    return results;
  }

  return Object.freeze({ discover, discoverAlongRoute });
}
