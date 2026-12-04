export const initialRouteState = {
  origin: '',
  destination: '',
  originPlace: null,
  destinationPlace: null,
  travelMode: 'car',
  energyProfile: {
    energyType: 'petrol',
  },
  nearbyCategories: [],
  plannerExpanded: true,
  routes: [],
  selectedRouteId: null,
  routeResponse: null,
  resolvedPlaces: null,
  isLoadingRoute: false,
  routeError: '',
  activeRouteRequestId: null,
};

function invalidateRouteState(state, updates = {}) {
  return {
    ...state,
    ...updates,
    routes: [],
    selectedRouteId: null,
    routeResponse: null,
    resolvedPlaces: null,
    isLoadingRoute: false,
    routeError: updates.routeError ?? '',
    activeRouteRequestId: null,
    plannerExpanded: true,
  };
}

export function routeReducer(state, action) {
  switch (action.type) {
    case 'set-location':
      if (!['origin', 'destination'].includes(action.field)) return state;
      if (state[action.field] === action.value) return state;
      return invalidateRouteState(state, {
        [action.field]: action.value,
        [`${action.field}Place`]: null,
      });
    case 'select-location': {
      if (!['origin', 'destination'].includes(action.field)) return state;
      const place = action.place;
      const hasCoordinates = Number.isFinite(place?.latitude)
        && place.latitude >= -90
        && place.latitude <= 90
        && Number.isFinite(place?.longitude)
        && place.longitude >= -180
        && place.longitude <= 180;
      const name = typeof place?.display_name === 'string' && place.display_name.trim()
        ? place.display_name.trim()
        : typeof place?.name === 'string' ? place.name.trim() : '';
      if (!hasCoordinates || !name) return state;
      return invalidateRouteState(state, {
        [action.field]: name,
        [`${action.field}Place`]: place,
      });
    }
    case 'set-destination-from-poi': {
      const place = action.place;
      const hasCoordinates = Number.isFinite(place?.latitude)
        && place.latitude >= -90
        && place.latitude <= 90
        && Number.isFinite(place?.longitude)
        && place.longitude >= -180
        && place.longitude <= 180;
      return invalidateRouteState(state, {
        destination: place?.name ?? action.name ?? '',
        destinationPlace: hasCoordinates && typeof place?.name === 'string'
          ? place
          : null,
      });
    }
    case 'swap-locations':
      return invalidateRouteState(state, {
        origin: state.destination,
        destination: state.origin,
        originPlace: state.destinationPlace,
        destinationPlace: state.originPlace,
      });
    case 'set-travel-mode':
      return { ...state, travelMode: action.mode };
    case 'set-energy-profile-field': {
      const allowedEnergyTypes = ['petrol', 'diesel', 'electric'];
      const { field, value } = action;
      const energyProfile = state.energyProfile;

      if (field !== 'energyType' || !allowedEnergyTypes.includes(value)) return state;
      if (value === energyProfile.energyType) return state;
      return {
        ...state,
        energyProfile: { energyType: value },
      };
    }
    case 'toggle-nearby-category': {
      const isSelected = state.nearbyCategories.includes(action.category);
      const nearbyCategories = isSelected ? [] : [action.category];
      return { ...state, nearbyCategories };
    }
    case 'clear-routes':
      return invalidateRouteState(state);
    case 'set-route-error':
      return invalidateRouteState(state, { routeError: action.error ?? '' });
    case 'begin-route-request':
      return {
        ...invalidateRouteState(state),
        activeRouteRequestId: action.requestId,
        isLoadingRoute: true,
      };
    case 'show-routes':
      if (
        action.requestId !== undefined
          && state.activeRouteRequestId !== action.requestId
      ) return state;
      return {
        ...state,
        routes: action.routes,
        selectedRouteId: action.routes[0]?.id ?? null,
        routeResponse: action.response ?? null,
        resolvedPlaces: action.resolvedPlaces ?? null,
        isLoadingRoute: false,
        routeError: '',
        activeRouteRequestId: null,
        plannerExpanded: false,
      };
    case 'fail-route-request':
      if (state.activeRouteRequestId !== action.requestId) return state;
      return invalidateRouteState(state, { routeError: action.error ?? '' });
    case 'select-route':
      return { ...state, selectedRouteId: action.routeId };
    case 'edit-route':
      return invalidateRouteState(state);
    default:
      return state;
  }
}
