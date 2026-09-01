from __future__ import annotations

import asyncio
import csv
import math
import os
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from google.transit import gtfs_realtime_pb2
from dotenv import load_dotenv
from simulator import SimulatedFeed

load_dotenv()

MTS_API_KEY = os.getenv("MTS_API_KEY")
MTS_URL = "https://realtime.sdmts.com/api/api/gtfs_realtime/vehicle-positions-for-agency/MTS.pb"
USE_TEST_DATA_DEFAULT = os.getenv("USE_TEST_DATA", "false").lower() == "true"
ALLOWED_ORIGIN = os.getenv("ALLOWED_ORIGIN", "http://localhost:3000")
DEBUG = True

ROUTE_NAMES = {
    "510": "Blue",
    "520": "Orange",
    "530": "Green",
    "535": "Copper",
}


def _load_trip_data() -> dict[str, dict]:
    data_dir = os.path.join(os.path.dirname(__file__), '..', 'static_transit_data')
    trips: dict[str, dict] = {}
    with open(os.path.join(data_dir, 'trips.txt')) as f:
        for row in csv.DictReader(f):
            trips[row['trip_id']] = {
                'headsign': row.get('trip_headsign', ''),
                'direction_id': int(row.get('direction_id') or '0'),
                'shape_id': row.get('shape_id', ''),
            }
    return trips


def _load_trolley_shapes_by_id() -> dict[str, list]:
    """Load shape points indexed by shape_id for all non-S2 trolley trip shapes.

    Points are ordered start→terminal (GTFS spec), so bearing p0→p1 always
    equals the direction of travel for any trip using that shape.
    """
    data_dir = os.path.join(os.path.dirname(__file__), '..', 'static_transit_data')

    needed: set[str] = set()
    with open(os.path.join(data_dir, 'trips.txt')) as f:
        for row in csv.DictReader(f):
            sid = row.get('shape_id', '')
            if row['route_id'] in ROUTE_NAMES and not sid.startswith('S2_'):
                needed.add(sid)

    raw: dict[str, list] = {}
    with open(os.path.join(data_dir, 'shapes.txt')) as f:
        for row in csv.DictReader(f):
            sid = row['shape_id']
            if sid not in needed:
                continue
            raw.setdefault(sid, []).append((
                int(row['shape_pt_sequence']),
                float(row['shape_pt_lat']),
                float(row['shape_pt_lon']),
                float(row['shape_dist_traveled']),
            ))

    result: dict[str, list] = {}
    for sid, pts in raw.items():
        pts.sort(key=lambda x: x[0])
        result[sid] = [(lat, lon, dist) for _, lat, lon, dist in pts]
    return result


TRIP_DATA = _load_trip_data()
TROLLEY_SHAPES = _load_trolley_shapes_by_id()


def _bearing_along_shape(lat: float, lon: float, pts: list) -> float:
    """Project (lat, lon) onto shape points and return bearing p0→p1 of the nearest segment.

    Because GTFS shapes are ordered start→terminal, p0→p1 is always the
    correct direction of travel regardless of which direction the route runs.
    """
    if len(pts) < 2:
        return 0.0
    best_i, best_d2 = 0, float('inf')
    for i in range(len(pts) - 1):
        p0, p1 = pts[i], pts[i + 1]
        dlat, dlon = p1[0] - p0[0], p1[1] - p0[1]
        seg2 = dlat * dlat + dlon * dlon
        t = max(0.0, min(1.0, ((lat - p0[0]) * dlat + (lon - p0[1]) * dlon) / seg2)) if seg2 else 0.0
        d2 = (lat - p0[0] - t * dlat) ** 2 + (lon - p0[1] - t * dlon) ** 2
        if d2 < best_d2:
            best_d2, best_i = d2, i
    p0, p1 = pts[best_i], pts[best_i + 1]
    la1, lo1, la2, lo2 = map(math.radians, [p0[0], p0[1], p1[0], p1[1]])
    x = math.sin(lo2 - lo1) * math.cos(la2)
    y = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


app = FastAPI(title="TrolleyTracker API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[ALLOWED_ORIGIN],
    allow_methods=["GET"],
    allow_headers=["*"],
)

feed: Optional[SimulatedFeed] = None


@app.on_event("startup")
async def startup():
    global feed
    # Load shapes in a thread so the event loop stays unblocked
    feed = await asyncio.to_thread(SimulatedFeed)


@app.get("/routes")
def get_routes():
    """GeoJSON FeatureCollection of trolley route shapes with line colors."""
    if feed is None:
        raise HTTPException(status_code=503, detail="Server still starting up")
    return feed.get_routes_geojson()


@app.get("/stops")
def get_stops():
    """GeoJSON FeatureCollection of trolley stops."""
    if feed is None:
        raise HTTPException(status_code=503, detail="Server still starting up")
    return feed.get_stops_geojson()


@app.get("/vehicles")
async def get_vehicles(test: Optional[bool] = Query(default=None)):
    """
    Returns vehicle positions.
    ?test=true  — simulated vehicles (no API key needed)
    ?test=false — real MTS GTFS-RT feed
    Omit ?test to use the USE_TEST_DATA env var (default: false).
    """
    if feed is None:
        raise HTTPException(status_code=503, detail="Server still starting up")

    use_test = USE_TEST_DATA_DEFAULT if test is None else test

    if use_test:
        return {"vehicles": feed.get_vehicles(), "source": "simulated"}

    if not MTS_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="MTS_API_KEY not set — add it to backend/.env or use ?test=true"
        )

    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            response = await client.get(MTS_URL, params={"key": MTS_API_KEY})
            response.raise_for_status()
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"MTS API error: {e}")

    pb = gtfs_realtime_pb2.FeedMessage()
    pb.ParseFromString(response.content)
    if DEBUG:
        print(f"Fetched {len(pb.entity)} vehicle positions from MTS API")
        #print(f"First entity: {repr(pb.entity[0].vehicle.vehicle.id) if pb.entity else 'None'}")

    vehicles = []
    for entity in pb.entity:
        if not entity.HasField("vehicle"):
            continue
        v = entity.vehicle
        if not v.HasField("position"):
            continue
        route_id = v.trip.route_id if v.HasField("trip") else ""
        trip_id = v.trip.trip_id if v.HasField("trip") else ""
        trip_info = TRIP_DATA.get(trip_id, {})
        is_trolley = route_id in ROUTE_NAMES
        lat, lon = v.position.latitude, v.position.longitude
        shape_pts = TROLLEY_SHAPES.get(trip_info.get('shape_id', ''), [])
        bearing = _bearing_along_shape(lat, lon, shape_pts) if shape_pts else 0.0
        vehicles.append({
            "id": v.vehicle.id if v.HasField("vehicle") else "",
            "lat": lat,
            "lon": lon,
            "route_id": route_id,
            "route_name": ROUTE_NAMES.get(route_id, route_id),
            "label": v.vehicle.id if v.HasField("vehicle") else "",
            "trip_headsign": trip_info.get('headsign', ''),
            "bearing": round(bearing, 1),
            "is_trolley": is_trolley,
        })

    return {"vehicles": vehicles, "source": "live"}
