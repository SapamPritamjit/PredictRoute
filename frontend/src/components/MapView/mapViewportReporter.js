const VIEWPORT_FIELDS = ['south', 'west', 'north', 'east', 'zoom'];

function readViewport(map) {
  const bounds = map.getBounds();
  return {
    south: bounds.getSouth(),
    west: bounds.getWest(),
    north: bounds.getNorth(),
    east: bounds.getEast(),
    zoom: map.getZoom(),
  };
}

function sameViewport(first, second) {
  return first !== null
    && VIEWPORT_FIELDS.every((field) => first[field] === second[field]);
}

export function subscribeToMapViewport(map, onViewportChange) {
  let lastViewport = null;
  let disposed = false;
  const reportViewport = () => {
    if (disposed) return;
    const viewport = readViewport(map);
    if (sameViewport(lastViewport, viewport)) return;
    lastViewport = viewport;
    onViewportChange(viewport);
  };

  map.on('moveend', reportViewport);
  map.whenReady(reportViewport);

  return () => {
    disposed = true;
    map.off('moveend', reportViewport);
    map.off('load', reportViewport);
  };
}
