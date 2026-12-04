export const DEFAULT_ORIGIN = 'Connaught Place';
export const DEFAULT_DESTINATION = 'India Gate';

export { TRAVEL_MODES } from './travelMode.js';

export const NEARBY_CATEGORIES = [
  { id: 'shops', label: 'Shops', icon: 'shop' },
  { id: 'hospitals', label: 'Hospitals', icon: 'hospital' },
  { id: 'markets', label: 'Markets', icon: 'market' },
  { id: 'parking', label: 'Parking', icon: 'parking' },
];

const MOCK_ROUTES = [
  {
    id: 'janpath',
    name: 'Sample option A',
    description: 'Illustrative comparison option; no street-level geometry is provided.',
    etaMinutes: 18,
    distanceKm: 5.2,
    traffic: 'Moderate',
    trafficLevel: 'moderate',
    recommended: true,
    color: '#148b83',
  },
  {
    id: 'barakhamba',
    name: 'Sample option B',
    description: 'Illustrative comparison option; no street-level geometry is provided.',
    etaMinutes: 22,
    distanceKm: 6.1,
    traffic: 'Smooth',
    trafficLevel: 'smooth',
    recommended: false,
    color: '#6d9fa1',
  },
  {
    id: 'tilak-marg',
    name: 'Sample option C',
    description: 'Illustrative comparison option; no street-level geometry is provided.',
    etaMinutes: 25,
    distanceKm: 6.8,
    traffic: 'Heavy',
    trafficLevel: 'heavy',
    recommended: false,
    color: '#d28a62',
  },
];

const MOCK_POIS = [
  { id: 'shop-janpath', name: 'Janpath Market', category: 'shops', position: [28.6253, 77.2197], source: 'demo' },
  { id: 'shop-palika', name: 'Palika Bazaar', category: 'shops', position: [28.6327, 77.2187], source: 'demo' },
  { id: 'hospital-rml', name: 'Dr. Ram Manohar Lohia Hospital', category: 'hospitals', position: [28.6268, 77.2043], source: 'demo' },
  { id: 'hospital-lnjp', name: 'Lok Nayak Hospital', category: 'hospitals', position: [28.6405, 77.2411], source: 'demo' },
  { id: 'market-khan', name: 'Khan Market', category: 'markets', position: [28.6005, 77.2275], source: 'demo' },
  { id: 'market-janpath', name: 'Janpath Market', category: 'markets', position: [28.6253, 77.2197], source: 'demo' },
  { id: 'parking-cp', name: 'Connaught Place parking', category: 'parking', position: [28.6331, 77.2161], source: 'demo' },
  { id: 'parking-india-gate', name: 'India Gate parking area', category: 'parking', position: [28.6111, 77.2311], source: 'demo' },
];

export function getMockRoutes() {
  return MOCK_ROUTES;
}

export function getMockPois(selectedCategories) {
  const selected = new Set(selectedCategories);
  return MOCK_POIS.filter((poi) => selected.has(poi.category));
}
