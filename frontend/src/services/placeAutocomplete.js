import { searchPlaces } from './predictRouteApi.js';
import { RESOURCE_BUDGETS } from './resourceBudgets.js';

export const MIN_PLACE_QUERY_LENGTH = 3;
export const PLACE_SEARCH_DEBOUNCE_MS = RESOURCE_BUDGETS.autocomplete.debounceMs;
export const MAX_PLACE_SUGGESTIONS = RESOURCE_BUDGETS.autocomplete.maxSuggestions;

export function moveAutocompleteActiveIndex(currentIndex, key, suggestionCount) {
  if (!Number.isFinite(suggestionCount) || suggestionCount <= 0) return -1;
  const count = Math.floor(suggestionCount);
  const current = Number.isInteger(currentIndex) && currentIndex >= 0 && currentIndex < count
    ? currentIndex
    : -1;

  if (key === 'ArrowDown') return current >= count - 1 ? 0 : current + 1;
  if (key === 'ArrowUp') return current <= 0 ? count - 1 : current - 1;
  return current;
}

export function createPlaceAutocompleteSearch({
  searchPlacesImpl = searchPlaces,
  debounceMs = PLACE_SEARCH_DEBOUNCE_MS,
  cacheTtlMs = RESOURCE_BUDGETS.autocomplete.cacheTtlMs,
  maxCacheEntries = RESOURCE_BUDGETS.autocomplete.cacheEntries,
  maxSuggestions = MAX_PLACE_SUGGESTIONS,
  requestTimeoutMs = RESOURCE_BUDGETS.autocomplete.requestTimeoutMs,
  now = Date.now,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
} = {}) {
  const boundedCacheTtlMs = Number.isFinite(cacheTtlMs) ? Math.max(0, cacheTtlMs) : RESOURCE_BUDGETS.autocomplete.cacheTtlMs;
  const boundedCacheEntries = Number.isFinite(maxCacheEntries)
    ? Math.max(0, Math.floor(maxCacheEntries))
    : RESOURCE_BUDGETS.autocomplete.cacheEntries;
  const boundedMaxSuggestions = Number.isFinite(maxSuggestions)
    ? Math.max(0, Math.floor(maxSuggestions))
    : MAX_PLACE_SUGGESTIONS;
  const boundedRequestTimeoutMs = Number.isFinite(requestTimeoutMs)
    ? Math.max(1, Math.floor(requestTimeoutMs))
    : RESOURCE_BUDGETS.autocomplete.requestTimeoutMs;
  let requestId = 0;
  let timer = null;
  let controller = null;
  let requestTimeoutTimer = null;
  const responseCache = new Map();

  function cancel(forRequestId) {
    if (forRequestId !== undefined && forRequestId !== requestId) return;
    requestId += 1;
    if (timer !== null) {
      clearTimer(timer);
      timer = null;
    }
    controller?.abort();
    controller = null;
    if (requestTimeoutTimer !== null) {
      clearTimer(requestTimeoutTimer);
      requestTimeoutTimer = null;
    }
  }

  function search(query, onStateChange) {
    cancel();
    const currentRequestId = ++requestId;
    const normalizedQuery = query.trim();

    if (normalizedQuery.length < MIN_PLACE_QUERY_LENGTH) {
      onStateChange({
        query,
        suggestions: [],
        loading: false,
        error: '',
        searched: false,
      });
      return () => cancel(currentRequestId);
    }

    const cacheKey = normalizedQuery.toLocaleLowerCase();
    const cachedEntry = responseCache.get(cacheKey);
    if (cachedEntry && cachedEntry.expiresAt <= now()) responseCache.delete(cacheKey);
    const currentCacheEntry = responseCache.get(cacheKey);
    if (currentCacheEntry) {
      if (import.meta.env?.DEV) console.debug('[Autocomplete] Cache hit', { queryLength: normalizedQuery.length });
      responseCache.delete(cacheKey);
      responseCache.set(cacheKey, currentCacheEntry);
      onStateChange({
        query,
        suggestions: currentCacheEntry.suggestions,
        loading: false,
        error: '',
        searched: true,
      });
      return () => cancel(currentRequestId);
    }

    if (import.meta.env?.DEV) console.debug('[Autocomplete] Cache miss', { queryLength: normalizedQuery.length });
    onStateChange({
      query,
      suggestions: [],
      loading: true,
      error: '',
      searched: false,
    });

    timer = setTimer(async () => {
      timer = null;
      const requestController = new AbortController();
      const startedAt = now();
      controller = requestController;
      let timedOut = false;
      try {
        const timeout = new Promise((resolve, reject) => {
          requestTimeoutTimer = setTimer(() => {
            timedOut = true;
            requestController.abort();
            const error = new Error('Place search timed out. Try again.');
            error.name = 'TimeoutError';
            reject(error);
          }, boundedRequestTimeoutMs);
        });
        const request = Promise.resolve(searchPlacesImpl(normalizedQuery, {
          signal: requestController.signal,
        }));
        const suggestions = await Promise.race([request, timeout]);
        clearTimer(requestTimeoutTimer);
        requestTimeoutTimer = null;
        if (currentRequestId !== requestId || requestController.signal.aborted) return;
        controller = null;
        const validSuggestions = Array.isArray(suggestions)
          ? suggestions.slice(0, boundedMaxSuggestions)
          : [];
        if (import.meta.env?.DEV) {
          console.debug('[Autocomplete] Search completed', {
            elapsedMs: now() - startedAt,
            resultCount: validSuggestions.length,
            measurement: 'Search wall time; not browser paint time',
          });
        }
        responseCache.set(cacheKey, {
          suggestions: validSuggestions,
          expiresAt: now() + boundedCacheTtlMs,
        });
        while (responseCache.size > boundedCacheEntries) {
          responseCache.delete(responseCache.keys().next().value);
        }
        onStateChange({
          query,
          suggestions: validSuggestions,
          loading: false,
          error: '',
          searched: true,
        });
      } catch (error) {
        clearTimer(requestTimeoutTimer);
        requestTimeoutTimer = null;
        if (currentRequestId !== requestId || (requestController.signal.aborted && !timedOut)) return;
        controller = null;
        const message = timedOut
          ? 'Place search timed out. Try again.'
          : error instanceof Error ? error.message : 'Place search failed. Try again.';
        if (import.meta.env?.DEV) {
          console.warn('[Autocomplete] Search failed', {
            elapsedMs: now() - startedAt,
            error: message,
            measurement: 'Search wall time; not browser paint time',
          });
        }
        onStateChange({
          query,
          suggestions: [],
          loading: false,
          error: message,
          searched: true,
        });
      }
    }, debounceMs);

    return () => cancel(currentRequestId);
  }

  return { search, cancel };
}
