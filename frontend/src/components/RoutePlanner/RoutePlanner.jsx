import { memo, useCallback, useEffect, useRef, useState } from 'react';
import Icon from '../Icon.jsx';
import { usePlaceAutocomplete } from '../../hooks/usePlaceAutocomplete.js';
import {
  canSubmitRoute,
  getRouteEligibilityMessage,
} from '../../services/predictRouteApi.js';
import {
  MIN_PLACE_QUERY_LENGTH,
  moveAutocompleteActiveIndex,
} from '../../services/placeAutocomplete.js';
import { POPULAR_DELHI_PLACES } from '../../services/popularPlaces.js';
import { NEARBY_CATEGORIES, POI_ZOOM_IN_MESSAGE } from '../../services/poiDiscovery.js';
import { getTravelModeNotice, TRAVEL_MODES } from '../../services/travelMode.js';
import VehicleEnergyProfile from './VehicleEnergyProfile.jsx';

function placeLabel(place) {
  return typeof place.display_name === 'string' && place.display_name.trim()
    ? place.display_name.trim()
    : place.name;
}

function optionId(kind, index) {
  return `${kind}-place-option-${index}`;
}

const LocationField = memo(function LocationField({ kind, value, placeholder, onChange, onSelect }) {
  const [focused, setFocused] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const fieldRef = useRef(null);
  const { state: search, dismissSuggestions } = usePlaceAutocomplete(value);
  const query = value.trim();
  const isQueryEmpty = query.length === 0;
  const hasCurrentSearch = search.query === value;
  const isSearching = !isQueryEmpty
    && query.length >= MIN_PLACE_QUERY_LENGTH
    && (!hasCurrentSearch || search.loading);
  const suggestions = isQueryEmpty
    ? POPULAR_DELHI_PLACES
    : hasCurrentSearch ? search.suggestions : [];
  const showSuggestions = focused;
  const label = kind === 'origin' ? 'Origin' : 'Destination';
  const listboxId = `${kind}-place-suggestions`;

  useEffect(() => {
    setActiveIndex(-1);
  }, [value]);

  useEffect(() => {
    if (!focused) return undefined;

    const closeWhenOutside = (event) => {
      if (!fieldRef.current?.contains(event.target)) {
        setFocused(false);
        setActiveIndex(-1);
      }
    };
    document.addEventListener('pointerdown', closeWhenOutside);
    return () => document.removeEventListener('pointerdown', closeWhenOutside);
  }, [focused]);

  function selectPlace(place) {
    const selectedLabel = placeLabel(place);
    dismissSuggestions(selectedLabel);
    setFocused(false);
    setActiveIndex(-1);
    onSelect(place);
  }

  function handleKeyDown(event) {
    if (event.key === 'Escape') {
      setFocused(false);
      setActiveIndex(-1);
      return;
    }

    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      setActiveIndex((current) => moveAutocompleteActiveIndex(
        current,
        event.key,
        suggestions.length,
      ));
      return;
    }

    if (event.key === 'Enter' && activeIndex >= 0 && suggestions[activeIndex]) {
      event.preventDefault();
      selectPlace(suggestions[activeIndex]);
    }
  }

  function renderSuggestion(place, index) {
    const title = place.name || place.display_name;
    const detail = place.name && place.display_name && place.name !== place.display_name
      ? place.display_name
      : '';
    const id = optionId(kind, index);

    return (
      <button
        className="autocomplete-option"
        id={id}
        key={place.id ?? `${place.osm_type ?? 'place'}-${place.osm_id ?? index}-${place.latitude}-${place.longitude}`}
        type="button"
        role="option"
        aria-selected={activeIndex === index}
        title={place.display_name || title}
        onMouseDown={(event) => event.preventDefault()}
        onMouseEnter={() => setActiveIndex(index)}
        onClick={() => selectPlace(place)}
      >
        <span>{title}</span>
        {detail && <small>{detail}</small>}
      </button>
    );
  }

  return (
    <div
      ref={fieldRef}
      className="location-autocomplete"
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) {
          setFocused(false);
          setActiveIndex(-1);
        }
      }}
    >
      <label className={`location-field location-field--${kind}`}>
        <span className="location-marker" aria-hidden="true" />
        <span className="location-kind">{kind === 'origin' ? 'From' : 'To'}</span>
        <input
          aria-label={label}
          aria-autocomplete="list"
          aria-controls={listboxId}
          aria-expanded={showSuggestions}
          aria-activedescendant={activeIndex >= 0 && suggestions[activeIndex]
            ? optionId(kind, activeIndex)
            : undefined}
          autoComplete="off"
          role="combobox"
          type="text"
          value={value}
          placeholder={placeholder}
          onFocus={() => {
            setFocused(true);
            setActiveIndex(-1);
          }}
          onKeyDown={handleKeyDown}
          onChange={(event) => {
            onChange(event.target.value);
            setActiveIndex(-1);
          }}
        />
        {value && (
          <button
            className="location-clear-button"
            type="button"
            aria-label={`Clear ${label.toLowerCase()}`}
            onClick={() => {
              onChange('');
              setActiveIndex(-1);
            }}
          >
            <span aria-hidden="true">×</span>
          </button>
        )}
      </label>
      {showSuggestions && (
        <div className="autocomplete-listbox" id={listboxId} role="listbox" aria-label={`${label} suggestions`}>
          {isQueryEmpty ? (
            <>
              <div className="autocomplete-section-label">Popular places</div>
              {POPULAR_DELHI_PLACES.map(renderSuggestion)}
            </>
          ) : query.length < MIN_PLACE_QUERY_LENGTH ? (
            <div className="autocomplete-message" role="status">
              Type at least {MIN_PLACE_QUERY_LENGTH} characters to search places.
            </div>
          ) : isSearching ? (
            <div className="autocomplete-message" role="status" aria-live="polite">
              <span className="autocomplete-spinner" aria-hidden="true" /> Searching places…
            </div>
          ) : hasCurrentSearch && search.error ? (
            <div className="autocomplete-message autocomplete-message--error" role="alert">
              {search.error}
            </div>
          ) : suggestions.length > 0 ? suggestions.map(renderSuggestion) : search.searched ? (
            <div className="autocomplete-message" role="status">
              No matching place was found inside the Delhi/NCR search bounds. A result must still be close to a connected mapped road to route.
            </div>
          ) : (
            <div className="autocomplete-message" role="status">
              Edit the place name to search for alternatives.
            </div>
          )}
        </div>
      )}
    </div>
  );
});

const RoutePlanner = memo(function RoutePlanner({
  expanded,
  origin,
  destination,
  originPlace,
  destinationPlace,
  travelMode,
  energyProfile = { energyType: 'petrol' },
  onEnergyProfileChange,
  nearbyCategories,
  poiLoading = false,
  poiError = '',
  poiCount = 0,
  poiFreshness = '',
  poiBroadZoom = false,
  onPoiRetry,
  onLocationChange,
  onLocationSelect,
  onSwap,
  onTravelModeChange,
  onNearbyCategoryToggle,
  onFindRoute,
  onEdit,
  isLoading = false,
  errorMessage = '',
}) {
  const routeEligibilityMessage = getRouteEligibilityMessage(originPlace, destinationPlace);
  const updateOrigin = useCallback((value) => onLocationChange('origin', value), [onLocationChange]);
  const selectOrigin = useCallback((place) => onLocationSelect('origin', place), [onLocationSelect]);
  const updateDestination = useCallback((value) => onLocationChange('destination', value), [onLocationChange]);
  const selectDestination = useCallback((place) => onLocationSelect('destination', place), [onLocationSelect]);

  if (!expanded) {
    return (
      <section className="floating-card planner-card planner-card--compact" aria-label="Route summary">
        <div className="compact-route-icon"><Icon name="route" size={18} /></div>
        <div className="compact-route-names">
          <span>{origin || 'Choose origin'}</span>
          <Icon name="arrow" size={14} />
          <span>{destination || 'Choose destination'}</span>
        </div>
        <button className="edit-route-button" type="button" onClick={onEdit}>
          <Icon name="edit" size={15} /> Edit
        </button>
      </section>
    );
  }

  return (
    <section className="floating-card planner-card" aria-labelledby="planner-heading">
      <div className="eyebrow">Delhi / NCR <span>·</span> Route planner</div>
      <h1 id="planner-heading">Where are you going?</h1>

      <form onSubmit={onFindRoute} aria-busy={isLoading}>
        <div className="location-fields">
          <LocationField
            kind="origin"
            value={origin}
            placeholder="Search for a starting point"
            onChange={updateOrigin}
            onSelect={selectOrigin}
          />
          <LocationField
            kind="destination"
            value={destination}
            placeholder="Search for a destination"
            onChange={updateDestination}
            onSelect={selectDestination}
          />
          <button className="swap-button" type="button" onClick={onSwap} aria-label="Swap origin and destination" title="Swap locations">
            <Icon name="swap" size={17} />
          </button>
        </div>

        <div className="planner-section">
          <div className="section-heading">
            <span>Travel mode</span>
            <span className="section-hint">Car routing only</span>
          </div>
          <div className="choice-grid mode-grid" role="group" aria-label="Travel mode">
            {TRAVEL_MODES.map((mode) => (
              <button
                className={`choice-button${travelMode === mode.id ? ' is-active' : ''}`}
                type="button"
                key={mode.id}
                aria-pressed={travelMode === mode.id}
                onClick={() => onTravelModeChange(mode.id)}
              >
                <Icon name={mode.icon} size={18} />
                <span>{mode.label}</span>
              </button>
            ))}
          </div>
          {getTravelModeNotice(travelMode) && (
            <p className="travel-mode-notice" role="status">
              {getTravelModeNotice(travelMode)}
            </p>
          )}
        </div>

        <VehicleEnergyProfile
          energyProfile={energyProfile}
          travelMode={travelMode}
          onEnergyProfileChange={onEnergyProfileChange}
          variant="planner"
        />

        {routeEligibilityMessage && (originPlace || destinationPlace) && (
          <p className="route-form-message" role="status">{routeEligibilityMessage}</p>
        )}
        <button
          className="find-route-button"
          type="submit"
          disabled={isLoading || !canSubmitRoute(originPlace, destinationPlace)}
        >
          <Icon name="route" size={17} />
          <span>{isLoading ? 'Finding route…' : 'Find route'}</span>
          {!isLoading && <Icon name="arrow" size={17} />}
        </button>
        {isLoading && <p className="route-form-message" role="status">Requesting road routes for the selected places…</p>}
        {errorMessage && <p className="route-form-message route-form-message--error" role="alert">{errorMessage}</p>}
      </form>

      <div className="nearby-section">
        <div className="section-heading">
          <span>Explore nearby</span>
          <span className="section-hint">Geoapify Places</span>
        </div>
        <div className="choice-grid nearby-grid" role="group" aria-label="Nearby place categories">
          {NEARBY_CATEGORIES.map((category) => (
            <button
              className={`choice-button${nearbyCategories.includes(category.id) ? ' is-active' : ''}`}
              type="button"
              key={category.id}
              aria-pressed={nearbyCategories.includes(category.id)}
              onClick={() => onNearbyCategoryToggle(category.id)}
            >
              <Icon name={category.icon} size={17} />
              <span>{category.label}</span>
            </button>
          ))}
        </div>
      </div>
      <p className={`planner-note${poiError ? ' planner-note--error' : ''}`} role={poiError ? 'alert' : 'status'}>
        {poiError ? (
          <>
            {poiError}
            {poiError !== POI_ZOOM_IN_MESSAGE && (
              <>
                {' '}
                <button className="poi-retry-button" type="button" onClick={onPoiRetry} disabled={poiLoading}>
                  Retry
                </button>
              </>
            )}
          </>
        ) : poiLoading
          ? `Searching Geoapify Places in the visible map area…${poiCount > 0 ? ` ${poiCount} previously loaded markers remain visible.` : ''}`
          : nearbyCategories.length === 0
            ? 'Select a category to discover places in the visible map area.'
            : poiCount === 0
              ? poiBroadZoom
                ? POI_ZOOM_IN_MESSAGE
                : 'No named places in the visible map area were found in Geoapify Places.'
              : `${poiCount} mapped place${poiCount === 1 ? '' : 's'} currently displayed.`}
      </p>

      {poiFreshness && (
        <p className="planner-note" aria-live="polite">
          {poiFreshness === 'cached'
            ? 'Showing cached Geoapify Places results.'
            : poiFreshness === 'mixed'
              ? 'Showing a mix of cached and fresh Geoapify Places results.'
              : 'Showing fresh results from Geoapify Places.'}
        </p>
      )}
      <p className="planner-note">Interactive markers are named Geoapify Places records; raster basemap labels are not clickable, and no locations are fabricated.</p>
    </section>
  );
});

export default RoutePlanner;
