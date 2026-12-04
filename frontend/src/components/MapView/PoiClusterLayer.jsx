import { memo, useEffect, useRef } from 'react';
import L from 'leaflet';
import { useMap } from 'react-leaflet';
import {
  buildPoiClusterIndex,
  clustersForBounds,
  poiForClusterFeature,
  poisForCluster,
  selectIndividualPoi,
} from '../../services/poiClustering.js';
import { OSM_MAX_ZOOM } from '../../services/mapTileConfig.js';

const CATEGORY_LABELS = {
  shops: 'Shop',
  hospitals: 'Hospital',
  markets: 'Market',
  parking: 'Parking',
};

const poiIcons = {
  shops: ['S', 'poi-pin--shops'],
  hospitals: ['+', 'poi-pin--hospitals'],
  markets: ['M', 'poi-pin--markets'],
  parking: ['P', 'poi-pin--parking'],
};

const poiIconCache = Object.fromEntries(
  Object.entries(poiIcons).map(([category, [symbol, className]]) => [
    category,
    L.divIcon({
      className: 'map-custom-icon',
      html: `<span class="poi-pin ${className}">${symbol}</span>`,
      iconSize: [30, 34],
      iconAnchor: [15, 17],
    }),
  ]),
);

function clusterIcon(count) {
  const size = count >= 1000 ? 58 : count >= 100 ? 52 : 46;
  return L.divIcon({
    className: 'poi-cluster-icon',
    html: `<span class="poi-cluster-count">${count}</span>`,
    iconSize: [size, size],
    iconAnchor: [size / 2, size / 2],
  });
}

function openClusterPlacesPopup(map, index, feature, pois, onSelectPoi) {
  const container = document.createElement('div');
  container.className = 'poi-cluster-popup';
  const heading = document.createElement('strong');
  heading.textContent = `${feature.properties.point_count} nearby places`;
  container.append(heading);

  const list = document.createElement('ul');
  for (const place of poisForCluster(index, feature, pois)) {
    const item = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = `${place.name} · ${CATEGORY_LABELS[place.category] ?? 'Nearby place'}`;
    button.addEventListener('click', () => {
      map.closePopup();
      onSelectPoi(place);
    });
    item.append(button);
    list.append(item);
  }
  container.append(list);

  L.popup({ maxWidth: 300 })
    .setLatLng([feature.geometry.coordinates[1], feature.geometry.coordinates[0]])
    .setContent(container)
    .openOn(map);
}

function PoiClusterLayer({ pois, onSelectPoi }) {
  const map = useMap();
  const onSelectPoiRef = useRef(onSelectPoi);
  onSelectPoiRef.current = onSelectPoi;

  useEffect(() => {
    const poiLayer = L.layerGroup().addTo(map);
    const prepared = buildPoiClusterIndex(pois);
    let lastViewportKey = null;

    const renderVisibleFeatures = () => {
      const mapBounds = map.getBounds();
      const zoom = map.getZoom();
      const bounds = {
        south: mapBounds.getSouth(),
        west: mapBounds.getWest(),
        north: mapBounds.getNorth(),
        east: mapBounds.getEast(),
      };
      const viewportKey = `${bounds.south},${bounds.west},${bounds.north},${bounds.east},${zoom}`;
      if (viewportKey === lastViewportKey) return;
      lastViewportKey = viewportKey;

      const startedAt = globalThis.performance?.now?.() ?? Date.now();
      const features = clustersForBounds(prepared.index, bounds, zoom);
      poiLayer.clearLayers();

      let renderedClusters = 0;
      let renderedIndividualMarkers = 0;
      for (const feature of features) {
        const [longitude, latitude] = feature.geometry.coordinates;
        if (feature.properties.cluster) {
          renderedClusters += 1;
          const marker = L.marker([latitude, longitude], {
            icon: clusterIcon(feature.properties.point_count),
            title: `${feature.properties.point_count} nearby places. Click to expand.`,
            keyboard: true,
            riseOnHover: true,
          });
          marker.on('click', () => {
            const expansionZoom = prepared.index.getClusterExpansionZoom(feature.properties.cluster_id);
            const maxZoom = map.getMaxZoom() ?? OSM_MAX_ZOOM;
            if (expansionZoom > map.getZoom() && expansionZoom <= maxZoom) {
              map.setView([latitude, longitude], expansionZoom, { animate: true });
              return;
            }
            openClusterPlacesPopup(
              map,
              prepared.index,
              feature,
              prepared.pois,
              (place) => onSelectPoiRef.current?.(place),
            );
          });
          poiLayer.addLayer(marker);
          continue;
        }

        const place = poiForClusterFeature(feature, prepared.pois);
        if (!place) continue;
        renderedIndividualMarkers += 1;
        const marker = L.marker([latitude, longitude], {
          icon: poiIconCache[place.category],
          title: place.name,
          keyboard: true,
          riseOnHover: true,
        });
        marker.on('click', () => {
          selectIndividualPoi(feature, prepared.pois, (selectedPlace) => (
            onSelectPoiRef.current?.(selectedPlace)
          ));
        });
        poiLayer.addLayer(marker);
      }

      const layerUpdateMs = (globalThis.performance?.now?.() ?? Date.now()) - startedAt;
      if (import.meta.env?.DEV) {
        console.debug('[POI] Cluster layer update', {
          receivedPois: prepared.receivedCount,
          uniqueValidPois: prepared.uniqueValidCount,
          clustersRendered: renderedClusters,
          individualMarkersRendered: renderedIndividualMarkers,
          processingMs: Number(prepared.processingMs.toFixed(2)),
          layerUpdateMs: Number(layerUpdateMs.toFixed(2)),
          measurement: 'JavaScript cluster query and layer updates; not browser paint time',
          zoom,
        });
      }
    };

    renderVisibleFeatures();
    map.on('moveend zoomend', renderVisibleFeatures);
    return () => {
      map.off('moveend zoomend', renderVisibleFeatures);
      map.removeLayer(poiLayer);
    };
  }, [map, pois]);

  return null;
}

export default memo(PoiClusterLayer);
