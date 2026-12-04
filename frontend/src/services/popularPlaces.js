function popularPlace(id, name, displayName, latitude, longitude) {
  return Object.freeze({
    id,
    name,
    display_name: displayName,
    latitude,
    longitude,
    position: Object.freeze([latitude, longitude]),
    source: 'popular',
  });
}

export const POPULAR_DELHI_PLACES = Object.freeze([
  popularPlace('popular-connaught-place', 'Connaught Place', 'Connaught Place, New Delhi', 28.6315, 77.2167),
  popularPlace('popular-india-gate', 'India Gate', 'India Gate, New Delhi', 28.6129, 77.2295),
  popularPlace('popular-new-delhi-station', 'New Delhi Railway Station', 'New Delhi Railway Station, New Delhi', 28.6431, 77.2197),
  popularPlace('popular-lotus-temple-road', 'Lotus Temple Road', 'Lotus Temple Road, New Delhi', 28.5497028, 77.2585025),
  popularPlace('popular-igi-airport', 'Indira Gandhi International Airport', 'Indira Gandhi International Airport, New Delhi', 28.5562, 77.1000),
  popularPlace('popular-noida-sector-18', 'Noida Sector 18', 'Sector 18, Noida, Uttar Pradesh', 28.5708, 77.3260),
]);
