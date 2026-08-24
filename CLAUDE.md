# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

TrolleyTracker is a live train radar for San Diego MTS Trolleys — a React SPA that renders real-time trolley vehicle positions on an interactive Mapbox map, backed by a FastAPI Python server that proxies the MTS GTFS-Realtime feed.

## Commands

```bash
# Frontend (React)
npm start                          # dev server at localhost:3000 (hot reload)
npm run build                      # production build to /build
npm test -- --watchAll=false       # run tests once

# Backend (FastAPI)
cd backend
source venv_trolley/bin/activate
uvicorn main:py --reload           # API server at localhost:8000
```

## Architecture

**Two-process dev setup**: the React frontend (`localhost:3000`) fetches all data from the FastAPI backend (`localhost:8000`). Both must be running for the app to work.

### Frontend (`src/`)

`index.jsx` → `app.jsx` → `map.jsx`. All meaningful logic is in `map.jsx`.

**`src/map.jsx`** — class component wrapping a raw `mapboxgl.Map` instance:
- Map initialized in `componentDidMount`, attached via `this.mapContainer` ref.
- `this.mapLoaded` flag gates all source/layer mutations — only safe after `map.on('load', ...)` fires.
- `fetchData()` polls `GET /vehicles` every 30 seconds; `TEST_MODE` constant switches between simulated and live data.
- `updateLabelPositions()` runs after each fetch and on `moveend` — it queries rendered route segments in screen space and picks the label anchor direction (8 candidates) that maximizes distance from the nearest route line.
- Layer insertion order matters: routes and stops are inserted **before** `vehicle-circles` so vehicles always render on top.

**Map credentials** (in `map.jsx`):
- Mapbox token: `jjmelons` account public token
- Style: `mapbox://styles/jjmelons/cl6pk0ila006k15pc5pzb14j2`

**Line identifiers** — route names used as keys throughout frontend and backend:
- `"Blue"` (route 510), `"Orange"` (route 520), `"Green"` (route 530), `"Copper"` (route 535)

### Backend (`backend/`)

**`main.py`** — FastAPI app with three endpoints:
- `GET /routes` — GeoJSON FeatureCollection of route shapes (colors from `simulator.py`)
- `GET /stops` — GeoJSON FeatureCollection of stops; `transfer: true` property marks multi-route stops
- `GET /vehicles?test=true|false` — vehicle positions; omit `?test` to use `USE_TEST_DATA` env var

**`simulator.py`** — `SimulatedFeed` class loaded at startup. Parses GTFS static files from `static_transit_data/` (shapes.txt, trips.txt, stop_times.txt, stops.txt) to build route geometries and stop lists. Simulates 3 vehicles per route bouncing end-to-end at 50 km/h.

**`backend/.env`** — contains `MTS_API_KEY` for the live MTS GTFS-RT endpoint (`realtime.sdmts.com`) and `USE_TEST_DATA` flag.

### Static Data (`static_transit_data/`)

Standard GTFS static feed files (shapes.txt, trips.txt, stops.txt, stop_times.txt, routes.txt, etc.) used by the simulator. Not committed to version control by default — must be obtained from MTS.

Route IDs `510`, `520`, `530`, `535` identify trolley lines; shape IDs prefixed with `S2_` are excluded (non-trolley variants).
