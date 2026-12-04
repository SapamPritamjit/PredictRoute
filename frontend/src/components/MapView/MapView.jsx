import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import L from 'leaflet';
import {
  MapContainer,
  TileLayer,
  ZoomControl,
  useMap,
} from 'react-leaflet';
import Icon from '../Icon.jsx';
import PlaceInfoCard from './PlaceInfoCard.jsx';
import RouteGeometryLayer from './RouteGeometryLayer.jsx';
import PoiClusterLayer from './PoiClusterLayer.jsx';
import { subscribeToMapViewport } from './mapViewportReporter.js';
import {
  positionsForRouteViewport,
  routeGeometriesForRoutes,
} from '../../services/routeGeometry.js';
import {
  ESRI_ATTRIBUTION,
  ESRI_IMAGERY_TILE_URL,
  ESRI_MAX_NATIVE_ZOOM,
  OSM_ATTRIBUTION,
  OSM_MAX_NATIVE_ZOOM,
  OSM_MAX_ZOOM,
  OSM_TILE_URL,
  OSM_TILE_OPTIONS,
} from '../../services/mapTileConfig.js';

const EMPTY_ROUTE_GEOMETRIES = Object.freeze([]);
const ignoreViewportChange = () => {};


function MapViewportReporter({ onViewportChange }) {
  const map = useMap();

  useEffect(
    () => subscribeToMapViewport(map, onViewportChange),
    [map, onViewportChange],
  );

  return null;
}

function RouteViewportManager({ routeGeometries, routeEndpoints, selectedRouteId }) {
  const map = useMap();

  useEffect(() => {
    let secondFrame;
    const firstFrame = window.requestAnimationFrame(() => {
      secondFrame = window.requestAnimationFrame(() => {
        const positions = positionsForRouteViewport(
          routeGeometries,
          routeEndpoints,
          selectedRouteId,
        );
        if (positions.length === 0) return;

        const bounds = L.latLngBounds(positions);
        if (!bounds.isValid()) return;

        const isSmallScreen = window.matchMedia('(max-width: 760px)').matches;
        const plannerRect = document.querySelector('.planner-stack')?.getBoundingClientRect();
        const resultsRect = document.querySelector('.route-results')?.getBoundingClientRect();
        const paddingTopLeft = isSmallScreen
          ? [16, Math.min((plannerRect?.bottom ?? 120) + 14, window.innerHeight * 0.75)]
          : [(plannerRect?.right ?? 358) + 18, 100];
        const paddingBottomRight = isSmallScreen
          ? [16, resultsRect
            ? Math.max(16, window.innerHeight - resultsRect.top + 16)
            : 24]
          : [24, 32];

        map.fitBounds(bounds, {
          paddingTopLeft,
          paddingBottomRight,
          maxZoom: 16,
          animate: false,
        });
      });
    });

    return () => {
      window.cancelAnimationFrame(firstFrame);
      if (secondFrame) window.cancelAnimationFrame(secondFrame);
    };
  }, [map, routeGeometries, routeEndpoints, selectedRouteId]);

  return null;
}


const MapView = memo(function MapView({
  routes,
  selectedRouteId,
  pois,
  routeGeometries = EMPTY_ROUTE_GEOMETRIES,
  routeEndpoints = null,
  selectedPoi = null,
  onSelectPoi,
  onClosePoi,
  onPoiDirections,
  onViewportChange = ignoreViewportChange,
}) {
  const [tileError, setTileError] = useState(false);
  const [tileErrorMessage, setTileErrorMessage] = useState('Some map tiles failed to load. Check your connection, then retry.');
  const [mapLayer, setMapLayer] = useState('street');
  const [tileRetryToken, setTileRetryToken] = useState(0);
  const tileStatsRef = useRef({ requested: 0, loaded: 0, failed: 0, startedAt: null });
  const handleTileLoadStart = useCallback(() => {
    const stats = tileStatsRef.current;
    if (stats.startedAt === null) stats.startedAt = Date.now();
    stats.requested += 1;
  }, []);
  const handleTileLoad = useCallback(() => {
    tileStatsRef.current.loaded += 1;
  }, []);
  const handleTileError = useCallback(() => {
    tileStatsRef.current.failed += 1;
    if (mapLayer === 'satellite') {
      setMapLayer('street');
      setTileErrorMessage('Satellite imagery could not be loaded. Street map is active.');
    } else {
      setTileErrorMessage('Some map tiles failed to load. Check your connection, then retry.');
    }
    setTileError(true);
  }, [mapLayer]);
  const handleMapLayerChange = useCallback((layer) => {
    setMapLayer(layer);
    setTileError(false);
    setTileErrorMessage('Some map tiles failed to load. Check your connection, then retry.');
    setTileRetryToken((token) => token + 1);
  }, []);
  const handleTileBatchLoad = useCallback(() => {
    const stats = tileStatsRef.current;
    if (import.meta.env?.DEV && stats.requested > 0) {
      console.debug('[Map] Tile batch settled', {
        requested: stats.requested,
        loaded: stats.loaded,
        failed: stats.failed,
        elapsedMs: stats.startedAt === null ? null : Date.now() - stats.startedAt,
        measurement: 'Leaflet tile load-event interval; not browser paint time',
      });
    }
    tileStatsRef.current = { requested: 0, loaded: 0, failed: 0, startedAt: null };
  }, []);
  const tileEventHandlers = useMemo(() => ({
    tileloadstart: handleTileLoadStart,
    tileload: handleTileLoad,
    tileerror: handleTileError,
    load: handleTileBatchLoad,
  }), [handleTileBatchLoad, handleTileError, handleTileLoad, handleTileLoadStart]);
  const visibleRouteGeometries = useMemo(
    () => routeGeometriesForRoutes(routes, routeGeometries),
    [routeGeometries, routes],
  );
  const visibleRouteEndpoints = routes.length > 0 ? routeEndpoints : null;
  const selectedGeometry = visibleRouteGeometries.find((geometry) => geometry.id === selectedRouteId);
  const selectedHasRoadGeometry = Array.isArray(selectedGeometry?.roadPositions)
    && selectedGeometry.roadPositions.length >= 2;
  const showGeometryWarning = routes.length > 0 && !selectedHasRoadGeometry;

  return (
    <div className="map-stage" aria-label="Interactive Delhi map">
      <MapContainer
        center={[28.6139, 77.209]}
        zoom={11}
        maxZoom={OSM_MAX_ZOOM}
        zoomControl={false}
        scrollWheelZoom
        className="leaflet-map"
      >
        <TileLayer
          key={`${mapLayer}-${tileRetryToken}`}
          attribution={mapLayer === 'satellite' ? ESRI_ATTRIBUTION : OSM_ATTRIBUTION}
          url={mapLayer === 'satellite' ? ESRI_IMAGERY_TILE_URL : OSM_TILE_URL}
          maxNativeZoom={mapLayer === 'satellite' ? ESRI_MAX_NATIVE_ZOOM : OSM_MAX_NATIVE_ZOOM}
          maxZoom={OSM_MAX_ZOOM}
          {...OSM_TILE_OPTIONS}
          eventHandlers={tileEventHandlers}
        />
        <ZoomControl position="topright" />
        <MapViewportReporter onViewportChange={onViewportChange} />
        <RouteViewportManager
          routeGeometries={visibleRouteGeometries}
          routeEndpoints={visibleRouteEndpoints}
          selectedRouteId={selectedRouteId}
        />
        <RouteGeometryLayer
          routes={routes}
          routeGeometries={visibleRouteGeometries}
          routeEndpoints={visibleRouteEndpoints}
          selectedRouteId={selectedRouteId}
        />
        <PoiClusterLayer pois={pois} onSelectPoi={onSelectPoi} />
      </MapContainer>
      <div className="map-layer-control" role="group" aria-label="Map layer">
        <button type="button" className={`map-layer-button${mapLayer === 'street' ? ' is-active' : ''}`} aria-pressed={mapLayer === 'street'} onClick={() => handleMapLayerChange('street')}>
          Street
        </button>
        <button type="button" className={`map-layer-button${mapLayer === 'satellite' ? ' is-active' : ''}`} aria-pressed={mapLayer === 'satellite'} onClick={() => handleMapLayerChange('satellite')}>
          Satellite
        </button>
      </div>
      {showGeometryWarning && (
        <div className="map-demo-state" role="status">
          <span className="map-demo-state-icon"><Icon name="route" size={19} /></span>
          <span className="map-demo-state-copy">
            <strong>Route geometry unavailable</strong>
            <span>No valid road-following coordinates were returned for this alternative; no route line is shown.</span>
          </span>
        </div>
      )}
      {tileError && (
        <div className="tile-error-notice" role="alert">
          <span>{tileErrorMessage}</span>
          <div className="tile-error-actions">
            <button
              type="button"
              onClick={() => {
                setTileError(false);
                setTileErrorMessage('Some map tiles failed to load. Check your connection, then retry.');
                setTileRetryToken((token) => token + 1);
              }}
            >
              Retry
            </button>
            <button type="button" onClick={() => setTileError(false)} aria-label="Dismiss map tile warning">×</button>
          </div>
        </div>
      )}
      <PlaceInfoCard place={selectedPoi} onClose={onClosePoi} onDirections={onPoiDirections} />
    </div>
  );
});

export default MapView;
