
import { routeGeometriesFromResponse } from './routeGeometry.js';
import { RESOURCE_BUDGETS } from './resourceBudgets.js';
import {
  DELHI_SEARCH_BIAS,
  isWithinRoutingCoverage,
  ROUTING_COVERAGE_BBOX,
} from './routingCoverage.js';

const API_BASE = '';

export class PredictRouteApiError extends Error {
  constructor(code, message, options = {}) {
    super(message, options);
    this.name = 'PredictRouteApiError';
    this.code = code;
    this.status = options.status ?? null;
    this.responseBody = options.responseBody ?? '';
  }
}

function responseMessage(payload, status) {
  const detail = payload?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail.trim();
  if (Array.isArray(detail)) {
    const messages = detail.map((item) => item?.msg).filter(Boolean);
    if (messages.length) return messages.join('; ');
  }
  return `Request failed (HTTP ${status}).`;
}

function isJsonContentType(contentType) {
  return /(?:^|\/|\+)json(?:\s*;|$)/i.test(contentType ?? '');
}

function responseExcerpt(body) {
  const excerpt = body.trim().replace(/\s+/g, ' ').slice(0, 240);
  return excerpt || '(empty response body)';
}

async function readJsonResponse(response, serviceLabel) {
  const contentType = response.headers?.get?.('content-type') ?? '';
  let rawBody;
  try {
    rawBody = await response.text();
  } catch (error) {
    throw new PredictRouteApiError(
      'invalid_json_response',
      `${serviceLabel} response could not be read (HTTP ${response.status}).`,
      { status: response.status, cause: error },
    );
  }

  let payload;
  let parseError = null;
  if (rawBody.trim()) {
    try {
      payload = JSON.parse(rawBody);
    } catch (error) {
      parseError = error;
    }
  }

  if (!response.ok) {
    if (
      response.status === 500
        && !isJsonContentType(contentType)
        && !rawBody.trim()
    ) {
      throw new PredictRouteApiError(
        'backend_unavailable',
        `FastAPI may be unavailable: the Vite development proxy returned HTTP 500 with an empty ${contentType || 'non-JSON'} response. Check the FastAPI process and verify that PREDICTROUTE_API_TARGET in frontend/vite.config.js points to its listening address.`,
        { status: response.status, responseBody: rawBody },
      );
    }

    const detail = payload && typeof payload === 'object'
      ? responseMessage(payload, response.status)
      : rawBody.trim() || `empty ${contentType || 'non-JSON'} response`;
    throw new PredictRouteApiError(
      'http_error',
      `${serviceLabel} returned HTTP ${response.status}: ${detail}`,
      { status: response.status, responseBody: rawBody },
    );
  }

  if (!isJsonContentType(contentType)) {
    throw new PredictRouteApiError(
      'invalid_json_response',
      `${serviceLabel} returned HTTP ${response.status} with unexpected content type ${contentType || '(missing)'}. Body: ${responseExcerpt(rawBody)}`,
      { status: response.status, responseBody: rawBody, cause: parseError ?? undefined },
    );
  }
  if (parseError || payload === undefined) {
    throw new PredictRouteApiError(
      'invalid_json_response',
      `${serviceLabel} returned invalid JSON (HTTP ${response.status}). Body: ${responseExcerpt(rawBody)}`,
      { status: response.status, responseBody: rawBody, cause: parseError ?? undefined },
    );
  }

  return payload;
}

async function fetchApi(url, options, serviceLabel, fetchImpl) {
  try {
    return await fetchImpl(url, options);
  } catch (error) {
    if (error?.name === 'AbortError') throw error;
    throw new PredictRouteApiError(
      'backend_unavailable',
      `Could not reach FastAPI while contacting ${serviceLabel}. Start the FastAPI process and verify that PREDICTROUTE_API_TARGET in frontend/vite.config.js points to its listening address.`,
      { cause: error },
    );
  }
}

export function hasValidCoordinates(place) {
  return Number.isFinite(place?.latitude)
    && place.latitude >= -90
    && place.latitude <= 90
    && Number.isFinite(place?.longitude)
    && place.longitude >= -180
    && place.longitude <= 180;
}

export function getRouteEligibilityMessage(origin, destination) {
  if (!origin || !destination) {
    return 'Choose both locations from autocomplete suggestions within supported Delhi/NCR coverage.';
  }
  if (!hasValidCoordinates(origin) || !hasValidCoordinates(destination)) {
    return 'Selected places must contain valid latitude and longitude coordinates. Choose both from the autocomplete suggestions.';
  }
  if (!isWithinRoutingCoverage(origin) || !isWithinRoutingCoverage(destination)) {
    return 'A selected place is outside the current graph’s mapped extent. Choose another Delhi/NCR result inside the routing area.';
  }
  return '';
}

export function canSubmitRoute(origin, destination) {
  return getRouteEligibilityMessage(origin, destination) === '';
}

export function isGraphSnapFailure(error) {
  const diagnostic = `${error?.message ?? ''} ${error?.responseBody ?? ''}`;
  return error?.status === 400
    && /nearest graph node|snap radius|disconnected section of the road network/i.test(diagnostic);
}

function routeDiagnostic(error) {
  if (typeof error?.responseBody === 'string') {
    try {
      const payload = JSON.parse(error.responseBody);
      if (typeof payload?.detail === 'string') return payload.detail;
    } catch {
      // Retain the typed error message when the body is not JSON.
    }
  }
  return error?.message ?? '';
}

function formatSnapDistance(value) {
  const meters = Number(value.replaceAll(',', ''));
  return Number.isFinite(meters)
    ? `${new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 }).format(meters)} m`
    : null;
}

export function friendlyRouteErrorMessage(error) {
  const diagnostic = routeDiagnostic(error);
  if (!isGraphSnapFailure(error)) {
    if (error?.status === 400 && /Routing error:\s*(?:UNREACHABLE|NO_ROUTE_OPTIONS)/i.test(diagnostic)) {
      return 'No road route could be found between these locations in the current supported graph. The mapped network may not contain a connected path; choose different road-level endpoints.';
    }
    if (error?.status === 400 && /(?:ORIGIN|DESTINATION)_OUTSIDE_SCC/i.test(diagnostic)) {
      const endpoint = /DESTINATION_OUTSIDE_SCC/i.test(diagnostic) ? 'destination' : 'origin';
      return `The ${endpoint} is on a disconnected section of the road network. Choose a location connected to the supported route graph.`;
    }
    return error instanceof Error ? error.message : 'Unable to calculate a route.';
  }

  const endpointMatch = diagnostic.match(/^(Origin|Destination):/i);
  const endpoint = endpointMatch?.[1]?.toLowerCase() ?? 'selected endpoint';
  const distanceMatch = diagnostic.match(/is\s+([\d,.]+)\s*m from nearest graph node/i);
  const radiusMatch = diagnostic.match(/the\s+([\d,.]+)\s*m snap radius/i);
  const distance = distanceMatch ? formatSnapDistance(distanceMatch[1]) : null;
  const radius = radiusMatch ? formatSnapDistance(radiusMatch[1]) : null;

  if (distance && radius && /disconnected section/i.test(diagnostic)) {
    return `The nearest road to the ${endpoint} is disconnected from the routable network; the nearest connected road is ${distance} away (snap limit ${radius}). No route was generated.`;
  }
  if (distance && radius) {
    return `The ${endpoint} is ${distance} from the nearest connected road node, beyond the ${radius} snap limit. This point is outside or sparsely covered by the current road graph; no route was generated.`;
  }
  return 'That selected place is not close enough to a supported connected road. Choose another location inside the mapped road network.';
}

function geocodingFailure(error) {
  if (error?.code === 'backend_unavailable' || error?.code === 'geocoding_failure') return error;
  return new PredictRouteApiError(
    'geocoding_failure',
    `Place search failed: ${error instanceof Error ? error.message : 'the geocoding service returned an error.'}`,
    { status: error?.status ?? null, responseBody: error?.responseBody ?? '', cause: error },
  );
}

export function getIndiaDepartureDateTime(date = new Date()) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date);
  const values = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  return `${values.year}-${values.month}-${values.day} ${values.hour}:00`;
}

export async function searchPlaces(query, { signal, fetchImpl = globalThis.fetch } = {}) {
  const normalizedQuery = query.trim();
  if (!normalizedQuery) {
    throw new PredictRouteApiError('geocoding_failure', 'Enter a place name before searching.');
  }

  const params = new URLSearchParams({
    q: normalizedQuery,
    lat: String(DELHI_SEARCH_BIAS.latitude),
    lon: String(DELHI_SEARCH_BIAS.longitude),
    bbox: ROUTING_COVERAGE_BBOX.join(','),
    limit: String(RESOURCE_BUDGETS.autocomplete.maxSuggestions),
  });
  const url = `${API_BASE}/api/places?${params.toString()}`;
  let payload;
  try {
    const response = await fetchApi(url, {
      headers: { Accept: 'application/json' },
      signal,
    }, 'place search', fetchImpl);
    payload = await readJsonResponse(response, 'Place search service');
  } catch (error) {
    if (error?.name === 'AbortError') throw error;
    throw geocodingFailure(error);
  }

  if (!Array.isArray(payload?.results)) {
    throw new PredictRouteApiError(
      'geocoding_failure',
      'Place search service returned an unexpected response (expected a results array).',
    );
  }
  return payload.results.filter((place) => {
    const label = typeof place?.display_name === 'string' ? place.display_name : place?.name;
    return hasValidCoordinates(place)
      && isWithinRoutingCoverage(place)
      && typeof label === 'string'
      && label.trim();
  });
}

export async function resolvePlace(query, options = {}) {
  const places = await searchPlaces(query, options);
  if (places.length === 0) {
    throw new PredictRouteApiError(
      'geocoding_failure',
      `No matching location was found inside the current Delhi/NCR search bounds for “${query.trim()}”. Try a more specific name; selected results must still be close to a connected mapped road.`,
    );
  }
  return places[0];
}

export async function resolveDestination(query, selectedPlace, options = {}) {
  if (
    selectedPlace
      && typeof selectedPlace.name === 'string'
      && selectedPlace.name.trim() === query.trim()
      && hasValidCoordinates(selectedPlace)
  ) {
    return selectedPlace;
  }
  return resolvePlace(query, options);
}

function validateRouteResponse(payload) {
  if (
    !payload
      || typeof payload !== 'object'
      || Array.isArray(payload)
      || payload.status !== 'success'
      || !Array.isArray(payload.route_options)
      || payload.route_options.length === 0
  ) {
    throw new PredictRouteApiError(
      'invalid_route_response',
      'Routing service returned an invalid response; expected status "success" and a non-empty route_options array.',
    );
  }

  const validOptions = payload.route_options.filter((option) => (
    typeof option?.id === 'string' && option.id.trim()
  ));
  if (validOptions.length === 0) {
    throw new PredictRouteApiError(
      'invalid_route_response',
      'Routing service returned no route alternatives with valid IDs.',
    );
  }

  const validGeometryIds = new Set(
    routeGeometriesFromResponse({ route_options: validOptions })
      .filter((geometry) => geometry.roadPositions.length >= 2)
      .map((geometry) => geometry.id),
  );
  if (!validOptions.some((option) => validGeometryIds.has(option.id))) {
    throw new PredictRouteApiError(
      'invalid_route_geometry',
      'Routing service returned route alternatives but no valid road geometry. Check route_coordinates for at least two valid [latitude, longitude] points.',
    );
  }

  return payload;
}

export async function requestRoute(origin, destination, {
  signal,
  fetchImpl = globalThis.fetch,
  departureDate = new Date(),
  requestTimeoutMs = RESOURCE_BUDGETS.routing.requestTimeoutMs,
  energyProfile,
  energyType = energyProfile?.energyType ?? 'petrol',
  travelMode = 'car',
} = {}) {
  const eligibilityMessage = getRouteEligibilityMessage(origin, destination);
  if (eligibilityMessage) {
    throw new PredictRouteApiError('invalid_route_request', eligibilityMessage);
  }

  const body = {
    origin_lat: origin.latitude,
    origin_lon: origin.longitude,
    dest_lat: destination.latitude,
    dest_lon: destination.longitude,
    departure_datetime: getIndiaDepartureDateTime(departureDate),
    travel_mode: travelMode,
    energy_type: energyType,
  };
  const requestController = new AbortController();
  const boundedTimeoutMs = Number.isFinite(requestTimeoutMs)
    ? Math.max(1, requestTimeoutMs)
    : RESOURCE_BUDGETS.routing.requestTimeoutMs;
  let timedOut = false;
  const abortFromCaller = () => requestController.abort();
  if (signal?.aborted) requestController.abort();
  else signal?.addEventListener('abort', abortFromCaller, { once: true });
  let timeoutId;
  const deadline = new Promise((resolve, reject) => {
    timeoutId = setTimeout(() => {
      timedOut = true;
      requestController.abort();
      const error = new Error('Route calculation timed out. Try again.');
      error.name = 'TimeoutError';
      reject(error);
    }, boundedTimeoutMs);
  });

  try {
    const request = (async () => {
      const response = await fetchApi(`${API_BASE}/route`, {
        method: 'POST',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(body),
        signal: requestController.signal,
      }, 'route service', fetchImpl);
      const payload = await readJsonResponse(response, 'Route service');
      return validateRouteResponse(payload);
    })();
    return await Promise.race([request, deadline]);
  } catch (error) {
    if (timedOut) {
      throw new PredictRouteApiError(
        'request_timeout',
        'Route calculation timed out. Try again.',
        { cause: error },
      );
    }
    throw error;
  } finally {
    clearTimeout(timeoutId);
    signal?.removeEventListener('abort', abortFromCaller);
  }
}
