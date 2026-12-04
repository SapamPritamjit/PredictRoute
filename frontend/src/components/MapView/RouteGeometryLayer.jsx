import { memo, useEffect, useMemo } from 'react';
import L from 'leaflet';
import { Marker, Polyline, Popup } from 'react-leaflet';
import { connectorRouteStyle, roadRouteStyle } from '../../services/routeStyle.js';
import { routeGeometriesForRoutes } from '../../services/routeGeometry.js';

const START_ICON = L.divIcon({
  className: 'map-custom-icon',
  html: '<span class="endpoint-pin endpoint-pin--start"><span></span></span>',
  iconSize: [24, 24],
  iconAnchor: [12, 12],
});

const END_ICON = L.divIcon({
  className: 'map-custom-icon',
  html: '<span class="endpoint-pin endpoint-pin--end"><span></span></span>',
  iconSize: [24, 24],
  iconAnchor: [12, 12],
});

const SNAP_ORIGIN_ICON = L.divIcon({
  className: 'map-custom-icon',
  html: '<span class="route-snap-point route-snap-point--origin"></span>',
  iconSize: [14, 14],
  iconAnchor: [7, 7],
});

const SNAP_DESTINATION_ICON = L.divIcon({
  className: 'map-custom-icon',
  html: '<span class="route-snap-point route-snap-point--destination"></span>',
  iconSize: [14, 14],
  iconAnchor: [7, 7],
});

const RouteGeometryLayer = memo(function RouteGeometryLayer({
  routes,
  routeGeometries,
  routeEndpoints,
  selectedRouteId,
}) {
  const availableGeometries = useMemo(
    () => routeGeometriesForRoutes(routes, routeGeometries),
    [routeGeometries, routes],
  );
  const orderedGeometries = useMemo(() => [...availableGeometries].sort((left, right) => {
    if (left.id === selectedRouteId) return 1;
    if (right.id === selectedRouteId) return -1;
    return 0;
  }), [availableGeometries, selectedRouteId]);
  const routesById = useMemo(() => new Map(routes.map((route) => [route.id, route])), [routes]);
  const selectedGeometry = availableGeometries.find((geometry) => geometry.id === selectedRouteId);
  const originPosition = routes.length > 0
    ? routeEndpoints?.origin ?? selectedGeometry?.positions[0]
    : null;
  const destinationPosition = routes.length > 0
    ? routeEndpoints?.destination
      ?? selectedGeometry?.positions[selectedGeometry.positions.length - 1]
    : null;
  const snappedEndpoints = (selectedGeometry?.connectors ?? []).flatMap((connector) => {
    const position = connector.endpoint === 'origin'
      ? connector.positions?.[1]
      : connector.positions?.[0];
    return Array.isArray(position)
      ? [{ endpoint: connector.endpoint, position }]
      : [];
  });

  useEffect(() => {
    if (!import.meta.env?.DEV || availableGeometries.length === 0) return undefined;
    const startedAt = globalThis.performance?.now?.() ?? Date.now();
    let secondFrame;
    const firstFrame = window.requestAnimationFrame(() => {
      secondFrame = window.requestAnimationFrame(() => {
        const frameIntervalMs = (globalThis.performance?.now?.() ?? Date.now()) - startedAt;
        console.debug('[Route] Post-commit frame interval', {
          alternatives: availableGeometries.length,
          vertices: availableGeometries.reduce((total, geometry) => total + geometry.positions.length, 0),
          frameIntervalMs: Number(frameIntervalMs.toFixed(2)),
          measurement: 'Two animation-frame interval after React commit; not exact render or paint time',
        });
      });
    });

    return () => {
      window.cancelAnimationFrame(firstFrame);
      if (secondFrame !== undefined) window.cancelAnimationFrame(secondFrame);
    };
  }, [availableGeometries, selectedRouteId]);

  return (
    <>
      {orderedGeometries.map((geometry) => {
        const selected = geometry.id === selectedRouteId;
        const route = routesById.get(geometry.id);
        const roadPositions = Array.isArray(geometry.roadPositions)
          ? geometry.roadPositions
          : geometry.positions;
        if (roadPositions.length < 2) return null;

        return (
          <Polyline
            key={geometry.id}
            positions={roadPositions}
            pathOptions={roadRouteStyle(route, selected)}
          />
        );
      })}
      {orderedGeometries.flatMap((geometry) => (
        (geometry.connectors ?? []).map((connector) => {
          const route = routesById.get(geometry.id);
          const selected = geometry.id === selectedRouteId;
          return (
            <Polyline
              key={`${geometry.id}-${connector.endpoint}-snap-connector`}
              positions={connector.positions}
              pathOptions={connectorRouteStyle(route, selected)}
            >
              <Popup>Endpoint snap connector; not road-routed.</Popup>
            </Polyline>
          );
        })
      ))}
      {snappedEndpoints.map(({ endpoint, position }) => (
        <Marker
          key={`${selectedGeometry.id}-${endpoint}-road-snap`}
          position={position}
          icon={endpoint === 'origin' ? SNAP_ORIGIN_ICON : SNAP_DESTINATION_ICON}
        >
          <Popup>{endpoint === 'origin' ? 'Origin snapped to road network' : 'Destination snapped to road network'}</Popup>
        </Marker>
      ))}
      {originPosition && (
        <Marker position={originPosition} icon={START_ICON}>
          <Popup>Route origin</Popup>
        </Marker>
      )}
      {destinationPosition && (
        <Marker position={destinationPosition} icon={END_ICON}>
          <Popup>Route destination</Popup>
        </Marker>
      )}
    </>
  );
});

export default RouteGeometryLayer;
