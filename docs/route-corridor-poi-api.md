# Route-corridor POI API proposal

The existing `GET /api/pois` endpoint remains a viewport search. A map
bounding rectangle is not a route corridor, so route-results discovery uses a
separate endpoint.

## Application API

`POST /api/pois/route`

Headers:

- `Content-Type: application/json`
- `X-POI-Request-ID: <opaque request identifier>` (optional)

JSON body:

```json
{
  "categories": ["shops", "hospitals", "markets", "parking"],
  "route_geometry": {
    "type": "LineString",
    "coordinates": [[77.209, 28.614], [77.216, 28.621]]
  },
  "corridor_meters": 500,
  "limit": 150
}
```

`coordinates` use GeoJSON `[longitude, latitude]` order and contain the
selected alternative's road geometry, excluding endpoint snap connectors.
The backend validates finite in-range coordinates, a bounded vertex count,
supported categories, a positive corridor no larger than Geoapify's 100 km
maximum, and the result limit. The initial configurable corridor is 500 m on
either side of the route.

The current graph metadata does not define an authoritative Delhi/NCR coverage
polygon. As a result, coordinate validation currently accepts any globally
valid LineString; it does not enforce graph-area membership. Before adding such
a restriction, derive and test a coverage boundary against actual route
geometries at the graph edges so valid selected routes are not rejected. This
is a remaining quota-protection limitation for the public route-search API.

A successful response has the same `{count, results}` contract as
`GET /api/pois`, preserving the existing place-card and marker data. The
backend calls Geoapify Places with one POST, passing the categories and a
`filter` of `{ "type": "polyline", "geometry": <LineString>, "buffer": 500 }`.
The Geoapify key remains exclusively in backend configuration and is supplied
to the upstream request by the backend; it is never part of browser URLs,
request bodies, response data, or logs.

The frontend keys cache and in-flight deduplication by normalized category
set, selected route coordinates, and corridor width. Changing the selected
alternative therefore queries its own corridor; reselecting an unchanged
alternative can use cached/in-flight results. Caller cancellation, bounded
requests, stale-response rejection, and result deduplication remain in force.
