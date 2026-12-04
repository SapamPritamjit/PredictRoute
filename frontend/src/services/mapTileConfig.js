export const ESRI_IMAGERY_TILE_URL = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
export const ESRI_ATTRIBUTION = 'Tiles &copy; Esri, Maxar, Earthstar Geographics, and the GIS User Community';
export const ESRI_MAX_NATIVE_ZOOM = 19;
export const OSM_TILE_URL = 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png';
export const OSM_MAX_NATIVE_ZOOM = 19;
export const OSM_MAX_ZOOM = OSM_MAX_NATIVE_ZOOM;
import { RESOURCE_BUDGETS } from './resourceBudgets.js';

export const OSM_TILE_OPTIONS = Object.freeze({
  keepBuffer: RESOURCE_BUDGETS.map.tileBuffer,
  updateWhenIdle: false,
  updateWhenZooming: true,
  updateInterval: 200,
});
export const OSM_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap contributors</a>';
