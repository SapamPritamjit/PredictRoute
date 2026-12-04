import Icon from '../Icon.jsx';
import { getTravelModeNotice, TRAVEL_MODES } from '../../services/travelMode.js';
import { NEARBY_CATEGORIES } from '../../services/poiDiscovery.js';
import {
  ENERGY_TYPE_DETAILS,
  estimateEnergyForRoute,
  formatEnergyAmount,
  formatRupees,
  VEHICLE_CATEGORY_DETAILS,
} from '../../services/energyEstimate.js';
import { getVehicleCategoryForTravelMode } from '../../services/travelMode.js';

const formatMetric = (value) => (
  Number.isInteger(value) ? String(value) : value.toFixed(1)
);

function RouteCard({ route, selected, onSelect, estimate, estimateAvailable }) {
  const estimateMessage = !estimateAvailable
    ? 'Energy estimates are unavailable for this travel mode.'
    : route.graphRoutedDistanceKm === null
      ? 'Energy estimate unavailable: graph-routed distance is missing.'
      : 'Backend estimate unavailable for this vehicle and energy profile.';
  const categoryLabel = VEHICLE_CATEGORY_DETAILS[estimate?.vehicleCategory]?.label;
  const energyLabel = ENERGY_TYPE_DETAILS[estimate?.energyType]?.label;
  const priceAmountUnit = estimate?.priceUnit?.split('/').at(-1);

  return (
    <button
      type="button"
      className={`route-option${selected ? ' is-selected' : ''}`}
      style={{ '--route-color': route.color }}
      aria-pressed={selected}
      onClick={() => onSelect(route.id)}
    >
      <span className="route-option-topline">
        <span className="route-option-title">
          <span className="route-swatch" />
          <span className="route-name">{route.name}</span>
        </span>
        <span className="route-eta">
          {route.etaMinutes === null ? '—' : formatMetric(route.etaMinutes)}
          {route.etaMinutes !== null && <small> min</small>}
        </span>
      </span>
      <span className="route-option-subline">
        <span>
          {route.distanceKm === null
            ? 'Distance unavailable'
            : `${formatMetric(route.distanceKm)} km · ${route.distanceBasis}`}
        </span>
        <span className={`geometry-label${route.geometryAvailable ? '' : ' geometry-label--missing'}`}>
          {route.geometryAvailable ? 'Road geometry' : 'No geometry'}
        </span>
        <span className="route-select-indicator" aria-hidden="true"><Icon name="check" size={14} /></span>
      </span>
      <span className={`route-energy-metrics${estimate ? '' : ' route-energy-metrics--empty'}`}>
        {estimate ? (
          <>
            <span>Approx. {formatEnergyAmount(estimate.energyConsumption)} {estimate.energyUnit}</span>
            <strong>{formatRupees(estimate.energyCostInr)} estimated cost</strong>
            <small>Vehicle profile: {categoryLabel} · {energyLabel}</small>
            <small>Efficiency assumption: {formatEnergyAmount(estimate.efficiency)} {estimate.efficiencyUnit}</small>
            <small>
              Energy price assumption: {formatRupees(estimate.energyPriceInr)}/{priceAmountUnit}
              {' '}· {estimate.referenceLocation}
            </small>
            <small className="route-energy-basis" title={estimate.estimateBasis}>
              Approximate reference estimate; energy prices are not live.
            </small>
          </>
        ) : estimateMessage}
      </span>
    </button>
  );
}

export default function RouteResults({
  routes,
  selectedRouteId,
  resolvedPlaces,
  travelMode,
  energyProfile = { energyType: 'petrol' },
  onEnergyProfileChange,
  onTravelModeChange,
  nearbyCategories = [],
  poiLoading = false,
  poiError = '',
  poiCount = 0,
  poiFreshness = '',
  corridorMeters = 500,
  onNearbyCategoryToggle,
  onPoiRetry,
  onSelectRoute,
}) {
  const selectedRoute = routes.find((route) => route.id === selectedRouteId) ?? routes[0];
  const estimateAvailable = Boolean(getVehicleCategoryForTravelMode(travelMode));

  return (
    <section className="floating-card route-results" aria-labelledby="results-heading">
      <div className="results-heading-row">
        <div>
          <p className="eyebrow">PredictRoute API</p>
          <h2 id="results-heading">Route alternatives</h2>
        </div>
        <span className="illustrative-tag">Road-network routes</span>
      </div>

      {getTravelModeNotice(travelMode) && (
        <p className="travel-mode-notice travel-mode-results-notice" role="note">
          {getTravelModeNotice(travelMode)}
        </p>
      )}

      <div className="results-estimate-profile" aria-label="Estimate profile">
        <label>
          <span>Travel mode</span>
          <select
            aria-label="Results travel mode"
            value={travelMode}
            onChange={(event) => onTravelModeChange?.(event.target.value)}
          >
            {TRAVEL_MODES.map(({ id, label }) => (
              <option key={id} value={id}>{label}</option>
            ))}
          </select>
        </label>
        <label>
          <span>Energy type</span>
          <select
            aria-label="Results energy type"
            value={energyProfile.energyType}
            onChange={(event) => onEnergyProfileChange?.('energyType', event.target.value)}
          >
            {Object.entries(ENERGY_TYPE_DETAILS).map(([value, details]) => (
              <option key={value} value={value}>{details.label}</option>
            ))}
          </select>
        </label>
      </div>
      <p className="energy-estimate-disclaimer" role="note">
        Estimates use backend-provided reference efficiency and energy prices. Actual consumption and cost may vary depending on vehicle condition, driving behaviour and energy prices.
      </p>

      <div className="route-options">
        {routes.map((route) => (
          <RouteCard
            key={route.id}
            route={route}
            selected={route.id === selectedRouteId}
            onSelect={onSelectRoute}
            estimate={estimateEnergyForRoute(route, travelMode, energyProfile.energyType)}
            estimateAvailable={estimateAvailable}
          />
        ))}
      </div>

      {selectedRoute && (
        <div className="selected-route-summary" aria-live="polite">
          <div className="selected-route-heading">
            <span className="selected-route-dot" style={{ backgroundColor: selectedRoute.color }} />
            <strong>{selectedRoute.name}</strong>
            <span>{selectedRoute.geometryAvailable ? 'Geometry available' : 'Geometry unavailable'}</span>
          </div>
          <p>
            {selectedRoute.geometryAvailable
              ? 'Road path returned by the connected routing API.'
              : 'The API returned no valid road-following geometry for this alternative; no route line is drawn.'}
          </p>
        </div>
      )}

      {resolvedPlaces && (
        <p className="resolved-route-locations">
          <span>Resolved locations</span>
          <span>{resolvedPlaces.origin} → {resolvedPlaces.destination}</span>
        </p>
      )}
      <p className="route-data-note">
        <Icon name="info" size={14} /> API route metrics; reported ETA excludes endpoint snap connectors.
      </p>

      <section className="route-nearby-section" aria-labelledby="route-nearby-heading">
        <div className="route-nearby-heading">
          <div>
            <h3 id="route-nearby-heading">Explore Nearby</h3>
            <p>Along the selected route · {corridorMeters} m corridor</p>
          </div>
          <span className="route-nearby-provider">Geoapify Places</span>
        </div>
        <div className="choice-grid nearby-grid route-nearby-categories" role="group" aria-label="Places along the selected route">
          {NEARBY_CATEGORIES.map((category) => (
            <button
              className={`choice-button${nearbyCategories.includes(category.id) ? ' is-active' : ''}`}
              type="button"
              key={category.id}
              aria-pressed={nearbyCategories.includes(category.id)}
              onClick={() => onNearbyCategoryToggle?.(category.id)}
            >
              <Icon name={category.icon} size={15} />
              <span>{category.label}</span>
            </button>
          ))}
        </div>
        {poiError ? (
          <p className="route-nearby-status route-nearby-status--error" role="alert">
            {poiError}
            {' '}
            <button type="button" className="poi-retry-button" onClick={onPoiRetry} disabled={poiLoading}>
              Retry
            </button>
          </p>
        ) : poiLoading ? (
          <p className="route-nearby-status" role="status">Searching within {corridorMeters} m of the selected road route…</p>
        ) : !selectedRoute?.geometryAvailable ? (
          <p className="route-nearby-status" role="status">Nearby search needs valid road geometry for the selected alternative.</p>
        ) : nearbyCategories.length === 0 ? (
          <p className="route-nearby-status" role="status">Choose a category to find places along this route.</p>
        ) : poiCount === 0 ? (
          <p className="route-nearby-status" role="status">No Geoapify places found within {corridorMeters} m of this route.</p>
        ) : (
          <p className="route-nearby-status" role="status">
            {poiCount} place{poiCount === 1 ? '' : 's'} mapped along this route.
          </p>
        )}
        {poiFreshness && (
          <p className="route-nearby-freshness" aria-live="polite">
            {poiFreshness === 'cached' ? 'Showing cached Geoapify Places results.' : 'Showing fresh Geoapify Places results.'}
          </p>
        )}
      </section>
    </section>
  );
}
