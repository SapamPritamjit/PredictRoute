export const NEARBY_CATEGORIES = [
  { id: 'shops', label: 'Shops', icon: 'shop' },
  { id: 'hospitals', label: 'Hospitals', icon: 'hospital' },
  { id: 'markets', label: 'Markets', icon: 'market' },
  { id: 'parking', label: 'Parking', icon: 'parking' },
];

import { RESOURCE_BUDGETS } from './resourceBudgets.js';

const CATEGORY_IDS = new Set(NEARBY_CATEGORIES.map(({ id }) => id));
const PREFERRED_OSM_VALUES = new Set([
  'supermarket', 'convenience', 'pharmacy', 'department_store',
  'hospital', 'marketplace', 'market', 'parking',
]);
const BOUNDS_PRECISION = 5;
const REQUEST_KEY_PRECISION = 3;
const ROUTE_COORDINATE_PRECISION = 6;
const MAX_ROUTE_VERTICES = 10_000;
const CELL_BOUNDARY_EPSILON = 1e-10;
export const MAX_POI_SEARCH_AREA_KM2 = RESOURCE_BUDGETS.poi.maxAreaKm2;
export const POI_ZOOM_IN_MESSAGE = 'Zoom in to search for nearby places in the visible map area.';
export const POI_DISPLAY_POLICY = Object.freeze({
  discoveryZoom: RESOURCE_BUDGETS.poi.discoveryZoom,
  localBelowZoom: RESOURCE_BUDGETS.poi.streetRenderZoom,
  localLimit: RESOURCE_BUDGETS.poi.renderedNeighborhoodPois,
  detailedLimit: RESOURCE_BUDGETS.poi.renderedStreetPois,
});

function roundCoordinate(value) {
  return Number(value.toFixed(BOUNDS_PRECISION));
}

function wrapLongitude(value) {
  if (value === 180 || value === -180) return value;
  return ((value + 180) % 360 + 360) % 360 - 180;
}

export function normalizePoiBounds(bounds) {
  const values = [bounds?.south, bounds?.west, bounds?.north, bounds?.east].map(Number);
  const [south, rawWest, north, rawEast] = values;
  const zoom = Number(bounds?.zoom);
  if (
    !values.every(Number.isFinite)
      || !Number.isFinite(zoom)
      || south < -90
      || north > 90
      || south > north
      || Math.abs(rawEast - rawWest) > 360
  ) {
    return null;
  }

  const crossesWorld = Math.abs(rawEast - rawWest) >= 360;
  return {
    south: roundCoordinate(south),
    west: crossesWorld ? -180 : roundCoordinate(wrapLongitude(rawWest)),
    north: roundCoordinate(north),
    east: crossesWorld ? 180 : roundCoordinate(wrapLongitude(rawEast)),
    zoom: roundCoordinate(zoom),
  };
}

export function poiBoundsAreaKm2(bounds) {
  const normalizedBounds = normalizePoiBounds(bounds);
  if (!normalizedBounds) return null;

  const { south, west, north, east } = normalizedBounds;
  const longitudeSpan = east >= west ? east - west : east + 360 - west;
  const radians = Math.PI / 180;
  const earthRadiusKm = 6371.0088;
  return earthRadiusKm ** 2
    * longitudeSpan * radians
    * Math.abs(Math.sin(north * radians) - Math.sin(south * radians));
}

export function isPoiAreaTooLarge(bounds) {
  const areaKm2 = poiBoundsAreaKm2(bounds);
  return areaKm2 !== null && areaKm2 > MAX_POI_SEARCH_AREA_KM2;
}

export function normalizePoiCategories(categories) {
  return [...new Set(
    (Array.isArray(categories) ? categories : []).filter((category) => CATEGORY_IDS.has(category)),
  )].sort();
}

const normalizedCategories = normalizePoiCategories;

export function poiDiscoveryKey(categories, bounds) {
  const normalizedBounds = normalizePoiBounds(bounds);
  const selectedCategories = normalizedCategories(categories);
  if (!normalizedBounds || selectedCategories.length === 0) return '';

  const { south, west, north, east, zoom } = normalizedBounds;
  return `${selectedCategories.join(',')}|${south},${west},${north},${east}|${zoom}`;
}

export function poiCellPlanForBounds(bounds, {
  maxCells = RESOURCE_BUDGETS.poi.maxCellsPerViewport,
  baseLatitudeDegrees = RESOURCE_BUDGETS.poi.baseCellLatitudeDegrees,
  baseLongitudeDegrees = RESOURCE_BUDGETS.poi.baseCellLongitudeDegrees,
} = {}) {
  const normalizedBounds = normalizePoiBounds(bounds);
  if (!normalizedBounds || isBroadPoiZoom(normalizedBounds.zoom)) {
    return { cells: [], tooMany: false, count: 0 };
  }

  const zoomLevel = Math.floor(normalizedBounds.zoom);
  const zoomScale = 2 ** Math.max(0, zoomLevel - RESOURCE_BUDGETS.poi.discoveryZoom);
  const latitudeStep = baseLatitudeDegrees / zoomScale;
  const longitudeStep = baseLongitudeDegrees / zoomScale;
  const firstRow = Math.floor(normalizedBounds.south / latitudeStep);
  const lastRow = Math.floor((normalizedBounds.north - CELL_BOUNDARY_EPSILON) / latitudeStep);
  const unwrappedEast = normalizedBounds.east >= normalizedBounds.west
    ? normalizedBounds.east
    : normalizedBounds.east + 360;
  const firstColumn = Math.floor(normalizedBounds.west / longitudeStep);
  const lastColumn = Math.floor((unwrappedEast - CELL_BOUNDARY_EPSILON) / longitudeStep);
  const rowCount = Math.max(0, lastRow - firstRow + 1);
  const columnCount = Math.max(0, lastColumn - firstColumn + 1);
  const count = rowCount * columnCount;
  const boundedMaxCells = Number.isFinite(maxCells)
    ? Math.max(1, Math.floor(maxCells))
    : RESOURCE_BUDGETS.poi.maxCellsPerViewport;
  if (count > boundedMaxCells) return { cells: [], tooMany: true, count };

  const cells = [];
  for (let row = firstRow; row <= lastRow; row += 1) {
    for (let column = firstColumn; column <= lastColumn; column += 1) {
      const rawWest = column * longitudeStep;
      const rawEast = rawWest + longitudeStep;
      const viewportEast = unwrappedEast;
      const south = Math.max(normalizedBounds.south, row * latitudeStep);
      const north = Math.min(normalizedBounds.north, (row + 1) * latitudeStep);
      const west = Math.max(normalizedBounds.west, rawWest);
      const east = Math.min(viewportEast, rawEast);
      if (north <= south || east <= west) continue;

      const cellBounds = normalizePoiBounds({
        south,
        west: wrapLongitude(west),
        north,
        east: wrapLongitude(east),
        zoom: normalizedBounds.zoom,
      });
      if (!cellBounds) continue;
      const queryIdentity = [
        cellBounds.south,
        cellBounds.west,
        cellBounds.north,
        cellBounds.east,
      ].map((coordinate) => coordinate.toFixed(BOUNDS_PRECISION)).join(',');
      cells.push({
        key: `${zoomLevel}:${row}:${column}:${queryIdentity}`,
        bounds: cellBounds,
      });
    }
  }
  return { cells, tooMany: false, count: cells.length };
}

export const MAX_POI_VIEWPORT_REQUESTS = 2;

export function poiViewportPlanForBounds(bounds, { maxRequests = MAX_POI_VIEWPORT_REQUESTS } = {}) {
  const normalizedBounds = normalizePoiBounds(bounds);
  if (!normalizedBounds || isBroadPoiZoom(normalizedBounds.zoom)) {
    return { cells: [], tooMany: false, count: 0 };
  }

  const { south, west, north, east } = normalizedBounds;
  if (north <= south) return { cells: [], tooMany: false, count: 0 };

  const longitudeWindows = west <= east
    ? [[west, east]]
    : [[west, 180], [-180, east]];
  const cells = longitudeWindows
    .filter(([windowWest, windowEast]) => windowEast > windowWest)
    .map(([windowWest, windowEast]) => {
      const queryBounds = {
        south,
        west: windowWest,
        north,
        east: windowEast,
        zoom: normalizedBounds.zoom,
      };
      const identity = [south, windowWest, north, windowEast]
        .map((coordinate) => coordinate.toFixed(BOUNDS_PRECISION))
        .join(',');
      return { key: identity, bounds: queryBounds };
    });
  const boundedMaxRequests = Number.isFinite(maxRequests)
    ? Math.max(1, Math.floor(maxRequests))
    : MAX_POI_VIEWPORT_REQUESTS;
  if (cells.length > boundedMaxRequests) {
    return { cells: [], tooMany: true, count: cells.length };
  }
  return { cells, tooMany: false, count: cells.length };
}

export function normalizePoiRouteCoordinates(routeCoordinates) {
  if (
    !Array.isArray(routeCoordinates)
      || routeCoordinates.length < 2
      || routeCoordinates.length > MAX_ROUTE_VERTICES
  ) return null;

  const coordinates = [];
  for (const position of routeCoordinates) {
    const [latitude, longitude] = Array.isArray(position) ? position : [];
    if (
      !Number.isFinite(latitude)
        || latitude < -90
        || latitude > 90
        || !Number.isFinite(longitude)
        || longitude < -180
        || longitude > 180
    ) return null;
    coordinates.push([latitude, longitude]);
  }
  return coordinates;
}

export function poiRouteRequestKey(categories, routeCoordinates, corridorMeters) {
  const selectedCategories = normalizedCategories(categories);
  const normalizedCoordinates = normalizePoiRouteCoordinates(routeCoordinates);
  if (
    selectedCategories.length === 0
      || !normalizedCoordinates
      || !Number.isFinite(corridorMeters)
      || corridorMeters <= 0
      || corridorMeters > 100_000
  ) return '';

  const pathIdentity = normalizedCoordinates.map(([latitude, longitude]) => (
    `${latitude.toFixed(ROUTE_COORDINATE_PRECISION)},${longitude.toFixed(ROUTE_COORDINATE_PRECISION)}`
  )).join(';');
  return `route|${selectedCategories.join(',')}|${corridorMeters}|${pathIdentity}`;
}

export function poiRequestKey(categories, bounds) {
  const normalizedBounds = normalizePoiBounds(bounds);
  const selectedCategories = normalizedCategories(categories);
  if (!normalizedBounds || selectedCategories.length === 0 || isBroadPoiZoom(normalizedBounds.zoom)) return '';

  const plan = poiViewportPlanForBounds(normalizedBounds);
  if (plan.tooMany) {
    const roundedBounds = [
      normalizedBounds.south,
      normalizedBounds.west,
      normalizedBounds.north,
      normalizedBounds.east,
    ].map((coordinate) => coordinate.toFixed(REQUEST_KEY_PRECISION));
    return `${selectedCategories.join(',')}|too-many|${roundedBounds.join(',')}`;
  }
  return `${selectedCategories.join(',')}|${plan.cells.map(({ key }) => key).join(';')}`;
}

export function poiDisplayLimitForZoom(zoom, policy = POI_DISPLAY_POLICY) {
  const numericZoom = Number(zoom);
  if (!Number.isFinite(numericZoom) || numericZoom < policy.discoveryZoom) return 0;
  if (numericZoom < policy.localBelowZoom) return policy.localLimit;
  return policy.detailedLimit;
}

export function isBroadPoiZoom(zoom, policy = POI_DISPLAY_POLICY) {
  return Number.isFinite(Number(zoom))
    && Number(zoom) < policy.discoveryZoom;
}

export function poiDiscoveryEligibility(categories, bounds) {
  const selectedCategories = normalizePoiCategories(categories);
  const normalizedBounds = normalizePoiBounds(bounds);
  const rawZoom = Number(bounds?.zoom);
  const zoom = normalizedBounds?.zoom ?? (Number.isFinite(rawZoom) ? rawZoom : null);
  const result = {
    selectedCategories,
    zoom,
    zoomThreshold: POI_DISPLAY_POLICY.discoveryZoom,
    eligible: false,
    reason: null,
    areaKm2: null,
    plannedCells: 0,
    maxCells: MAX_POI_VIEWPORT_REQUESTS,
  };

  if (!normalizedBounds) return { ...result, reason: 'invalid-bounds' };
  if (selectedCategories.length === 0) return { ...result, reason: 'no-category-selected' };
  if (isBroadPoiZoom(normalizedBounds.zoom)) return { ...result, reason: 'below-zoom-threshold' };

  const areaKm2 = poiBoundsAreaKm2(normalizedBounds);
  if (areaKm2 === null || areaKm2 > MAX_POI_SEARCH_AREA_KM2) {
    return { ...result, reason: 'area-too-large', areaKm2 };
  }

  const plan = poiViewportPlanForBounds(normalizedBounds);
  if (plan.tooMany) {
    return { ...result, reason: 'too-many-cells', areaKm2, plannedCells: plan.count };
  }
  if (plan.cells.length === 0) {
    return { ...result, reason: 'empty-cell-plan', areaKm2 };
  }

  return {
    ...result,
    eligible: true,
    areaKm2,
    plannedCells: plan.cells.length,
  };
}

function longitudeSpanForBounds(bounds) {
  return bounds.east >= bounds.west
    ? bounds.east - bounds.west
    : bounds.east + 360 - bounds.west;
}

function isLongitudeWithinBounds(longitude, bounds) {
  return bounds.west <= bounds.east
    ? longitude >= bounds.west && longitude <= bounds.east
    : longitude >= bounds.west || longitude <= bounds.east;
}

function comparePoiIds(first, second) {
  const firstPreferred = PREFERRED_OSM_VALUES.has(first.osmValue);
  const secondPreferred = PREFERRED_OSM_VALUES.has(second.osmValue);
  if (firstPreferred !== secondPreferred) return secondPreferred ? 1 : -1;
  if (first.category !== second.category) return first.category < second.category ? -1 : 1;
  if (first.id === second.id) return 0;
  return first.id < second.id ? -1 : 1;
}

export function selectPoisForDisplay(places, { bounds, zoom, categories } = {}) {
  const normalizedBounds = normalizePoiBounds({ ...bounds, zoom: zoom ?? bounds?.zoom });
  if (!normalizedBounds) return [];

  const uniqueById = new Map();
  for (const place of filterPoisByCategories(places, categories)) {
    if (
      place.latitude < normalizedBounds.south
        || place.latitude > normalizedBounds.north
        || !isLongitudeWithinBounds(place.longitude, normalizedBounds)
        || uniqueById.has(place.id)
    ) continue;
    uniqueById.set(place.id, place);
  }

  const sortedPois = [...uniqueById.values()].sort(comparePoiIds);
  const limit = poiDisplayLimitForZoom(normalizedBounds.zoom);
  if (limit === 0) return [];
  if (sortedPois.length <= limit) return sortedPois;

  const longitudeSpan = longitudeSpanForBounds(normalizedBounds);
  const latitudeSpan = normalizedBounds.north - normalizedBounds.south;
  const centerLatitude = (normalizedBounds.north + normalizedBounds.south) / 2;
  const projectedAspect = longitudeSpan * Math.max(0.05, Math.cos(centerLatitude * Math.PI / 180))
    / Math.max(latitudeSpan, 0.000001);
  const columns = Math.max(1, Math.min(limit, Math.floor(Math.sqrt(limit * projectedAspect))));
  const rows = Math.max(1, Math.floor(limit / columns));
  const buckets = new Map();
  for (const place of sortedPois) {
    let longitudeOffset = place.longitude - normalizedBounds.west;
    if (longitudeOffset < 0) longitudeOffset += 360;
    const column = Math.min(columns - 1, Math.floor(longitudeOffset / Math.max(longitudeSpan, 0.000001) * columns));
    const row = Math.min(rows - 1, Math.floor(
      (normalizedBounds.north - place.latitude) / Math.max(latitudeSpan, 0.000001) * rows,
    ));
    const bucketKey = `${row}:${column}`;
    if (!buckets.has(bucketKey)) buckets.set(bucketKey, []);
    buckets.get(bucketKey).push(place);
  }

  const orderedBuckets = [...buckets.entries()]
    .sort(([first], [second]) => {
      const [firstRow, firstColumn] = first.split(':').map(Number);
      const [secondRow, secondColumn] = second.split(':').map(Number);
      return firstRow - secondRow || firstColumn - secondColumn;
    })
    .map(([, bucket]) => bucket);
  const sample = [];
  for (let index = 0; sample.length < limit; index += 1) {
    let foundAtDepth = false;
    for (const bucket of orderedBuckets) {
      if (bucket[index]) {
        sample.push(bucket[index]);
        foundAtDepth = true;
        if (sample.length === limit) break;
      }
    }
    if (!foundAtDepth) break;
  }
  return sample;
}

export function isValidPoi(place) {
  return Boolean(
    place
      && typeof place.id === 'string'
      && place.id.trim()
      && typeof place.name === 'string'
      && place.name.trim()
      && CATEGORY_IDS.has(place.category)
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

export function filterPoisByCategories(places, categories) {
  const selected = new Set(
    (Array.isArray(categories) ? categories : []).filter((category) => CATEGORY_IDS.has(category)),
  );
  if (!Array.isArray(places) || selected.size === 0) return [];
  return places.filter((place) => isValidPoi(place) && selected.has(place.category));
}

export function retainPreviousPoisOnFailure(previousPlaces, categories) {
  return filterPoisByCategories(previousPlaces, categories);
}

export function poiMarkerPosition(place) {
  if (!isValidPoi(place)) return null;
  return [place.latitude, place.longitude];
}

export function poiMarkersForMap(places) {
  if (!Array.isArray(places)) return [];
  return places.flatMap((place) => {
    const position = poiMarkerPosition(place);
    return position ? [{ place, position }] : [];
  });
}

export function createDebouncedTask(delayMs = 350, {
  setTimer = setTimeout,
  clearTimer = clearTimeout,
} = {}) {
  let timer = null;
  let pendingKey = null;

  function cancel(key) {
    if (timer === null || (key !== undefined && key !== pendingKey)) return;
    clearTimer(timer);
    timer = null;
    pendingKey = null;
  }

  return {
    schedule(key, task) {
      if (key === pendingKey) return;
      cancel();
      pendingKey = key;
      timer = setTimer(() => {
        const scheduledKey = pendingKey;
        timer = null;
        pendingKey = null;
        task(scheduledKey);
      }, delayMs);
    },
    cancel,
  };
}
