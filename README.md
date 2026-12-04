# PredictRoute

A congestion-aware routing application for **Delhi/NCR** that takes the time of day into account when finding a route.

> **Status: work in progress.** PredictRoute is a college mini project under active development. Features and structure may change.

## What it does

Standard routing treats roads the same at 3 AM and at 6 PM. PredictRoute factors in expected traffic congestion for the departure time you choose, so the route and ETA reflect rush-hour vs. off-peak conditions.

- **Time-of-day routing**: compare routes for normal daytime, morning rush, evening rush, and night departures
- **Live traffic data**: uses the [TomTom](https://developer.tomtom.com/) API to bring in real-time traffic information
- **Forecast mode**: for dates beyond the available historical data, the mode switches to forecast automatically
- **Destination search**: search for places in Delhi/NCR using [Photon](https://photon.komoot.io/) geocoding
- **Nearby places**: discover shops, hospitals, markets, and parking in the visible map area through the backend Geoapify Places integration
- **Location options**: use your real GPS location or a built-in Delhi demo location (Safdarjung) so you can try the app from anywhere
- **Input validation**: origins and destinations are snapped to the road network, and locations outside Delhi/NCR return a clear error instead of a wrong route
- **Deterministic results**: the same request always returns the same route, distance, and ETA
- **Diagnostics**: each result shows origin type, distance, ETA, snap distances, mean/max congestion, and warnings

## Project structure

```
PredictRoute/
├── backend/                  # FastAPI backend (routing + API)
├── frontend/                 # React + Vite app, tests, and static assets
├── main.ipynb                # Notebook for data exploration and modelling
├── FIELD_TEST_CHECKLIST.md   # Manual field-testing scenarios
└── .gitignore
```

## Getting started

### Prerequisites

- Python 3.11 or newer (the pinned backend runtime was tested with CPython 3.11.16)
- Node.js 20 or newer with npm (React/Vite development and production build)
- A modern browser (Chrome, Edge, or Firefox)

### Backend installation

Clone the repository, then create and activate a Python 3.11 virtual environment
from the repository root. Install the production backend dependencies from
`backend/requirements.txt`:

```bash
git clone https://github.com/SapamPritamjit/PredictRoute.git
cd PredictRoute
```

Windows PowerShell:

```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r backend/requirements.txt
```

macOS/Linux:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r backend/requirements.txt
```

### Frontend installation and build

From the repository root, install the lockfile-pinned dependencies, run the
frontend tests, and build the React application:

```bash
cd frontend
npm ci
npm test
npm run build
```

The build creates ignored output under `frontend/build/` and `frontend/assets/`
and publishes a local `frontend/react-index.html`. FastAPI serves that React
entry after the build. To use Vite's development server instead, run the
backend in one terminal and `npm run dev` from `frontend/` in another, then
open <http://localhost:5173/>. Vite proxies API requests to the backend.

### Configuration

PredictRoute uses the TomTom API for live traffic data, so you need your own API key:

Create accounts with [TomTom](https://developer.tomtom.com/) and
[Geoapify](https://www.geoapify.com/) as needed. Keep credentials on the
backend, preferably in the Git-ignored `backend/.env` file:

```dotenv
TOMTOM_API_KEY=your_tomtom_key_here
GEOAPIFY_API_KEY=your_geoapify_key_here
```

Environment variables may be used instead. Neither credential is bundled into
the React application or sent in browser-visible request URLs. The React client
uses `/api/pois` for viewport discovery and `/api/pois/route` for places along
a selected route; `/api/nearby` remains available for legacy clients. Without
a Geoapify key, Photon autocomplete and routing remain available, while
Geoapify-backed discovery reports that it is not configured. Never place
provider credentials in frontend files or runtime configuration.

The client paces request starts at **5 requests per second** by default. This
preserves the previous 200 ms single-request interval; it is an application
default, **not a TomTom quota guarantee**. Configure the shared client rate
with `TOMTOM_REQUESTS_PER_SECOND` to match the quota for your TomTom account.
The client also caps its worker count at the lower of its configured concurrency
(default 8) and the ceiling of that request rate. It retries HTTP 429 responses
twice after the initial request, uses jittered exponential backoff (starting at
0.25 seconds and capped at 2 seconds) when `Retry-After` is absent, and honors
a valid `Retry-After` value when present. Connection and read-inactivity
timeouts default to 10 seconds; the batch deadline defaults to 8 seconds.
Rate pacing and `Retry-After` waits are separate from HTTP timeouts; if a rate
wait consumes the batch budget, the result is reported as timed out or not
started. The batch stops waiting for worker futures at the configured
cutoff (subject to normal scheduler overhead); it does not forcibly kill an
in-flight synchronous HTTP request. Results completed by
the deadline are returned with status/count metadata for failed, timed-out, and
not-started requests; unfinished requests are cancelled when possible and
otherwise finish under the configured HTTP timeouts.

> **Never commit your API key to GitHub.** Keep it in an environment variable or a `.env` file that is listed in `.gitignore`.

### Runtime artifacts

The backend needs the graph files, model, and serving lookup files listed in
[`backend/artifact_manifest.json`](backend/artifact_manifest.json). By default,
artifact paths are resolved from the repository root, preserving the existing
local layout:

```text
<artifact-root>/
├── catboost_model.pkl
└── cleaned/
    ├── graph/
    └── lookups/
```

Keep files in the relative paths recorded in the manifest. The manifest stays
with the backend code. For local development with artifacts in the repository's
existing locations, leave `PREDICTROUTE_ARTIFACT_DIR` unset. To use an external
artifact directory, set the variable to the directory that contains
`catboost_model.pkl` and `cleaned/` (not to either subdirectory):

```powershell
$env:PREDICTROUTE_ARTIFACT_DIR = "D:/PredictRouteArtifacts"
```

```bash
export PREDICTROUTE_ARTIFACT_DIR="/path/to/predictroute-artifacts"
```

Validate the configured directory before starting the API:

```bash
python -m backend.artifact_validation
```

The command also accepts an explicit root, which takes precedence over the
environment variable:

```bash
python -m backend.artifact_validation --artifact-root "D:/PredictRouteArtifacts"
```

Validation streams the required files and checks their manifest sizes and
SHA-256 digests. The API performs the same checks once at process startup and
stops with a list of missing or corrupted required files. Validation does not
deserialize the CatBoost model. The optional
`cleaned/lookups/replay_features.parquet` file is reported separately; its
absence does not block forecast serving, but replay mode needs it.

#### CatBoost model provisioning (manual; runtime download not implemented)

The production CatBoost artifact remains the original, uncompressed model. It
is an external artifact and is not a Git repository file:

- Google Drive source: <https://drive.google.com/file/d/1YCPV2zYK_S164GvEqSJ1VEaScrleHIO0/view?usp=sharing>
- Drive file ID: `1YCPV2zYK_S164GvEqSJ1VEaScrleHIO0`
- Expected original size: `899334309` bytes
- Expected SHA-256: `da47270ac8db2ce8ef3e269f556682ea2e60d04d5362abd74178bbac27666f5c`

Google Drive is currently a backup and manual provisioning source only. Direct
Google Drive runtime downloading has not been implemented or verified. After an
authorized download, put the model at `<artifact-root>/catboost_model.pkl` and
validate it with the artifact-validation command above. The integrity check must
succeed after every download. Do not change the manifest to describe a downloaded
file unless that file's actual size and SHA-256 have been verified.

The model alone is insufficient for serving: deployment also requires the graph
artifacts under `cleaned/graph/` and serving lookup artifacts under
`cleaned/lookups/`, with the manifest-relative paths and integrity values
preserved. Keep Drive credentials out of the repository, and do not expose
credentials or make the model publicly writable.

#### Deployment status

No deployment has been performed, and this repository has no deployment or
provisioning configuration. For any future host, provision the complete artifact
set separately from the application source, preserve the manifest-relative
layout, and confirm storage location and capacity before deployment.

**Deployment has not been performed.**

### Run the app

```bash
python -m uvicorn backend.api:app --host 127.0.0.1 --port 8000
```

After building the frontend as described above, open <http://localhost:8000/>
in your browser. For live frontend development, use the Vite URL instead.

### Try it quickly

1. Click **Use Delhi Demo Location** to set the origin to Safdarjung, Delhi.
2. Search for a destination such as "India Gate", "Connaught Place", or "AIIMS Delhi".
3. Pick a departure time and compare a rush-hour result with a night result.

### Map layers and place details

The React map defaults to OpenStreetMap streets and offers Esri World Imagery
satellite tiles. Both layers include provider attribution; satellite requests
use the public raster tile URL and do not require a browser-side API key. If
satellite tiles fail, the map returns to Street. Provider terms and usage
limits apply.

Photon powers destination autocomplete and selection details. Nearby discovery
uses the backend Geoapify integration, with viewport and selected-route
corridor endpoints (`/api/pois` and `/api/pois/route`). The earlier bounded
`/api/nearby` endpoint remains available for legacy clients. The React client
supports Shops, Hospitals, Markets, and Parking, with debouncing, cancellation,
result limits, deduplication, and clustering. Place details show coordinates
and only fields returned by the selected provider; no photo provider is
integrated, so photos are explicitly unavailable.

Route results compare **Fastest**, **Shortest**, and **Least Congested** options.
Each option includes its own route geometry, traffic metadata, and fuel/energy
estimates. Backend defaults provide estimates for the supported car and
motorcycle profiles; estimates are approximate and use configured Delhi price
assumptions, not live prices.

The prior vanilla frontend files are retained, but after a successful React
build FastAPI serves the generated `frontend/react-index.html` entry. That
entry is generated locally and ignored by Git; the tracked legacy
`frontend/index.html` is not overwritten by the publisher.

## Testing

With the runtime artifacts provisioned and `pytest` installed in the active
Python environment, run the complete backend suite from the repository root:

```bash
python -m pytest backend/test
```

The API tests use a mocked TomTom client and do not require live TomTom access.
Manual field-testing scenarios are listed in
[FIELD_TEST_CHECKLIST.md](FIELD_TEST_CHECKLIST.md). They cover geolocation, the
demo origin, destination search, time-of-day routing, error handling, and
diagnostics.

The in-app field-test log:

- is stored locally in your browser (`localStorage`)
- can be exported as JSON
- does **not** record coordinates or user identity

## Limitations

- Coverage is **Delhi/NCR only**
- Routes are limited by the road network snapping radius (400 m)
- Live traffic depends on the TomTom API (requires an API key and is subject to its rate limits and quotas)
- Estimates for other times and future dates rely on historical data and a forecasting approach
- Still a prototype: expect rough edges

## Roadmap

- [x] Add backend production requirements and installation instructions
- [ ] Document the data source and modelling approach (see `main.ipynb`)
- [x] Add automated backend API tests
- [x] Add map layer selection and Photon place details
- [ ] Improve forecast accuracy and evaluate it against held-out data
- [ ] Extend coverage beyond Delhi/NCR
- [ ] Add screenshots or a demo GIF

## Tech stack

- **Backend:** Python, FastAPI, Uvicorn
- **Frontend:** React, Vite, React Leaflet, and Leaflet
- **Maps:** OpenStreetMap streets and Esri World Imagery
- **Place search and discovery:** Photon, Geoapify, and Overpass integrations
- **Live traffic data:** TomTom API
- **Modelling and analysis:** Python, CatBoost, and Jupyter Notebook

## Contributing

This is a student project, but feedback and suggestions are welcome. Feel free to open an issue.

## Author

**Sapam Pritamjit**: [GitHub](https://github.com/SapamPritamjit)

