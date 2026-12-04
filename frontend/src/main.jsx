import React from 'react';
import { createRoot } from 'react-dom/client';
import 'leaflet/dist/leaflet.css';
import './styles/global.css';
import App from './App.jsx';

if (import.meta.env?.DEV && typeof PerformanceObserver !== 'undefined') {
  try {
    new PerformanceObserver((entries) => {
      for (const entry of entries.getEntries()) {
        console.debug('[Performance] Main-thread long task', {
          durationMs: Number(entry.duration.toFixed(1)),
          startTimeMs: Number(entry.startTime.toFixed(1)),
          measurement: 'JavaScript main-thread blocking duration; not browser paint time',
        });
      }
    }).observe({ type: 'longtask', buffered: true });
  } catch {
    // Long-task observation is not supported in every development browser.
  }
}

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
