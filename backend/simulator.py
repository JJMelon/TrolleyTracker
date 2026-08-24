from __future__ import annotations

import csv
import math
import os
import time

DATA_DIR = os.path.join(os.path.dirname(__file__), '..', 'static_transit_data')

TROLLEY_ROUTES = {
    "510": {"name": "Blue",   "color": "#0000FF"},
    "520": {"name": "Orange", "color": "#FF6600"},
    "530": {"name": "Green",  "color": "#009900"},
    "535": {"name": "Copper", "color": "#B87333"},
}

VEHICLES_PER_ROUTE = 3
SPEED_KM_PER_SEC = 50.0 / 3600.0  # 50 km/h in km/s


def _compute_bearing(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(math.radians, [lat1, lon1, lat2, lon2])
    dlon = lon2 - lon1
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def _bearing_at(points, dist, direction):
    """Compass bearing of travel at the given shape distance."""
    if len(points) < 2:
        return 0.0
    if dist <= points[0][2]:
        lo, hi = 0, 1
    elif dist >= points[-1][2]:
        lo, hi = len(points) - 2, len(points) - 1
    else:
        lo, hi = 0, len(points) - 1
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if points[mid][2] <= dist:
                lo = mid
            else:
                hi = mid
    p0, p1 = points[lo], points[hi]
    if direction >= 0:
        return _compute_bearing(p0[0], p0[1], p1[0], p1[1])
    return _compute_bearing(p1[0], p1[1], p0[0], p0[1])


def _load_headsigns():
    """Return {route_id: {direction_id: headsign}} for trolley routes."""
    headsigns: dict[str, dict[int, str]] = {}
    with open(os.path.join(DATA_DIR, 'trips.txt')) as f:
        for row in csv.DictReader(f):
            rid = row['route_id']
            if rid not in TROLLEY_ROUTES or row['shape_id'].startswith('S2_'):
                continue
            did = int(row.get('direction_id') or '0')
            headsign = row.get('trip_headsign', '')
            headsigns.setdefault(rid, {}).setdefault(did, headsign)
    return headsigns


def _load_trolley_shapes():
    """Return {route_id: [(lat, lon, dist_km), ...]} using the longest shape per route."""

    # Collect non-S2 shape_ids per route from trips.txt
    route_to_shape_ids: dict[str, set[str]] = {rid: set() for rid in TROLLEY_ROUTES}
    with open(os.path.join(DATA_DIR, 'trips.txt')) as f:
        for row in csv.DictReader(f):
            rid = row['route_id']
            sid = row['shape_id']
            if rid in TROLLEY_ROUTES and not sid.startswith('S2_'):
                route_to_shape_ids[rid].add(sid)

    needed_ids: set[str] = set()
    for ids in route_to_shape_ids.values():
        needed_ids.update(ids)

    # Read shapes.txt once, storing only needed shape_ids
    shape_data: dict[str, list[tuple]] = {}
    with open(os.path.join(DATA_DIR, 'shapes.txt')) as f:
        for row in csv.DictReader(f):
            sid = row['shape_id']
            if sid not in needed_ids:
                continue
            if sid not in shape_data:
                shape_data[sid] = []
            shape_data[sid].append((
                int(row['shape_pt_sequence']),
                float(row['shape_pt_lat']),
                float(row['shape_pt_lon']),
                float(row['shape_dist_traveled']),
            ))

    for sid in shape_data:
        shape_data[sid].sort(key=lambda x: x[0])

    # Pick the longest shape (by total dist) per route
    result: dict[str, list[tuple]] = {}
    for rid, shape_ids in route_to_shape_ids.items():
        best: list[tuple] = []
        best_dist = -1.0
        for sid in shape_ids:
            pts = shape_data.get(sid, [])
            if not pts:
                continue
            total = pts[-1][3]
            if total > best_dist:
                best_dist = total
                best = [(lat, lon, dist) for _, lat, lon, dist in pts]
        result[rid] = best

    return result


def _interpolate(points: list[tuple], dist: float) -> tuple[float, float]:
    """Linearly interpolate lat/lon at a given dist_traveled value."""
    if dist <= points[0][2]:
        return points[0][0], points[0][1]
    if dist >= points[-1][2]:
        return points[-1][0], points[-1][1]

    lo, hi = 0, len(points) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if points[mid][2] <= dist:
            lo = mid
        else:
            hi = mid

    p0, p1 = points[lo], points[hi]
    seg_len = p1[2] - p0[2]
    if seg_len == 0:
        return p0[0], p0[1]
    t = (dist - p0[2]) / seg_len
    return p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1])


def _load_trolley_stops() -> dict:
    """Return a GeoJSON FeatureCollection of stops for all trolley routes."""
    # One representative trip per route (direction 0, non-S2)
    route_trips: dict[str, str] = {}
    with open(os.path.join(DATA_DIR, 'trips.txt')) as f:
        for row in csv.DictReader(f):
            rid = row['route_id']
            if rid in TROLLEY_ROUTES and not row['shape_id'].startswith('S2_') and row['direction_id'] == '0':
                if rid not in route_trips:
                    route_trips[rid] = row['trip_id']

    target_trips = set(route_trips.values())
    trip_stops: dict[str, list[tuple]] = {t: [] for t in target_trips}

    with open(os.path.join(DATA_DIR, 'stop_times.txt')) as f:
        for row in csv.DictReader(f):
            if row['trip_id'] in target_trips:
                trip_stops[row['trip_id']].append((int(row['stop_sequence']), row['stop_id']))

    # route_id → ordered list of stop_ids
    route_stop_ids: dict[str, list[str]] = {}
    all_stop_ids: set[str] = set()
    for rid, tid in route_trips.items():
        ordered = [sid for _, sid in sorted(trip_stops.get(tid, []))]
        route_stop_ids[rid] = ordered
        all_stop_ids.update(ordered)

    # Load coordinates and names
    stop_details: dict[str, dict] = {}
    with open(os.path.join(DATA_DIR, 'stops.txt')) as f:
        for row in csv.DictReader(f):
            if row['stop_id'] in all_stop_ids:
                name = row['stop_name'].replace(' Station', '').strip()
                stop_details[row['stop_id']] = {
                    'name': name,
                    'lat': float(row['stop_lat']),
                    'lon': float(row['stop_lon']),
                }

    # Which routes serve each stop
    stop_routes: dict[str, set[str]] = {}
    for rid, sids in route_stop_ids.items():
        for sid in sids:
            stop_routes.setdefault(sid, set()).add(rid)

    features = []
    seen: set[str] = set()
    for rid, sids in route_stop_ids.items():
        for sid in sids:
            if sid in seen or sid not in stop_details:
                continue
            seen.add(sid)
            d = stop_details[sid]
            routes = list(stop_routes[sid])
            features.append({
                'type': 'Feature',
                'geometry': {'type': 'Point', 'coordinates': [d['lon'], d['lat']]},
                'properties': {
                    'name': d['name'],
                    'transfer': len(routes) > 1,
                },
            })

    return {'type': 'FeatureCollection', 'features': features}


class SimulatedFeed:
    def __init__(self):
        print("Loading trolley shapes and stops from static data…")
        self._shapes = _load_trolley_shapes()
        self._stops_geojson = _load_trolley_stops()
        self._headsigns = _load_headsigns()
        self._last_tick = time.monotonic()

        # Spread 3 vehicles evenly along each route; store (dist, direction) per vehicle
        self._positions: dict[tuple, tuple] = {}
        for rid, pts in self._shapes.items():
            if not pts:
                continue
            total = pts[-1][2]
            for i in range(VEHICLES_PER_ROUTE):
                self._positions[(rid, i)] = (total * i / VEHICLES_PER_ROUTE, 1)

        n_stops = len(self._stops_geojson['features'])
        print(f"SimulatedFeed ready — {sum(len(p) for p in self._shapes.values())} shape points, {n_stops} stops.")

    def get_vehicles(self) -> list[dict]:
        now = time.monotonic()
        elapsed = now - self._last_tick
        self._last_tick = now

        vehicles = []
        for rid, pts in self._shapes.items():
            if not pts:
                continue
            total = pts[-1][2]
            info = TROLLEY_ROUTES[rid]
            prefix = info["name"][0]  # B, O, G, C

            for i in range(VEHICLES_PER_ROUTE):
                key = (rid, i)
                dist, direction = self._positions[key]
                dist += SPEED_KM_PER_SEC * elapsed * direction
                if dist >= total:
                    dist = total
                    direction = -1
                elif dist <= 0:
                    dist = 0
                    direction = 1
                self._positions[key] = (dist, direction)

                lat, lon = _interpolate(pts, dist)
                direction_id = 0 if direction >= 0 else 1
                vehicles.append({
                    "id": f"sim-{rid}-{i}",
                    "lat": lat,
                    "lon": lon,
                    "route_id": rid,
                    "route_name": info["name"],
                    "label": f"{prefix}{i + 1:02d}",
                    "trip_headsign": self._headsigns.get(rid, {}).get(direction_id, ""),
                    "bearing": round(_bearing_at(pts, dist, direction), 1),
                    "is_trolley": True,
                })

        return vehicles

    def get_stops_geojson(self) -> dict:
        return self._stops_geojson

    def get_routes_geojson(self) -> dict:
        features = []
        for rid, pts in self._shapes.items():
            if not pts:
                continue
            info = TROLLEY_ROUTES[rid]
            features.append({
                "type": "Feature",
                "properties": {
                    "route_id": rid,
                    "route_name": info["name"],
                    "color": info["color"],
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[lon, lat] for lat, lon, _ in pts],
                },
            })
        return {"type": "FeatureCollection", "features": features}
