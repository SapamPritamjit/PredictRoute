import { useCallback, useEffect, useRef, useState } from 'react';
import { createPlaceAutocompleteSearch } from '../services/placeAutocomplete.js';

const emptyState = (query) => ({
  query,
  suggestions: [],
  loading: false,
  error: '',
  searched: false,
});

export function usePlaceAutocomplete(query) {
  const [state, setState] = useState(() => emptyState(query));
  const searchRef = useRef(null);
  const suppressedQueryRef = useRef(null);
  if (!searchRef.current) searchRef.current = createPlaceAutocompleteSearch();

  useEffect(() => {
    const normalizedQuery = query.trim();
    if (suppressedQueryRef.current !== null) {
      const suppressedQuery = suppressedQueryRef.current;
      suppressedQueryRef.current = null;
      if (normalizedQuery === suppressedQuery) {
        searchRef.current.cancel();
        setState(emptyState(query));
        return undefined;
      }
    }

    return searchRef.current.search(query, setState);
  }, [query]);

  useEffect(() => () => searchRef.current?.cancel(), []);

  const dismissSuggestions = useCallback((selectedQuery) => {
    const normalizedQuery = selectedQuery.trim();
    suppressedQueryRef.current = normalizedQuery;
    searchRef.current.cancel();
    setState(emptyState(selectedQuery));
  }, []);

  return { state, dismissSuggestions };
}
