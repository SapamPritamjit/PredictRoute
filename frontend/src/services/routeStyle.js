export function roadRouteStyle(route, selected) {
  return {
    color: route?.color ?? '#148b83',
    weight: selected ? 7 : 4,
    opacity: selected ? 0.94 : 0.48,
    lineCap: 'round',
    lineJoin: 'round',
    dashArray: selected ? undefined : '6 8',
  };
}

export function connectorRouteStyle(route, selected) {
  return {
    color: route?.color ?? '#148b83',
    weight: selected ? 2 : 1.5,
    opacity: selected ? 0.4 : 0.18,
    lineCap: 'round',
    lineJoin: 'round',
    dashArray: '2 6',
  };
}
