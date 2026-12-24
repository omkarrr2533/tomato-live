"""On-demand road directions. No router I/O in dispatch, SSE or DB transactions."""
import math
import os
import time
from collections import OrderedDict
from threading import Lock

import httpx

from .security import Problem

BASE = os.getenv("OSRM_URL", "https://routing.openstreetmap.de/routed-car").rstrip("/")
_lock = Lock()
_cache = OrderedDict()
_next_request = 0.0


def origin(row):
    return (row["lat"], row["lng"]) if row["seen_at"] else None


def metres(a, b):
    return 111_195 * math.hypot(a[0] - b[0], (a[1] - b[1]) * math.cos(math.radians(a[0])))


def cached(row):
    key = row["id"]
    with _lock:
        entry = _cache.get(key)
        if not entry:
            return None
        stamp, status, start, result = entry
        now = time.monotonic()
        if status != row["status"] or now - stamp > 120 or bool(start) != bool(origin(row)):
            return None
        if start:
            delta = metres(start, origin(row))
            if delta > 250 or (delta > 45 and now - stamp >= 20):
                return None
        return result


def cached_eta(row):
    if not row["rider_id"]:
        return None
    hit = cached(row)
    return hit["eta_seconds"] if hit else None


def directions(row, pickup):
    global _next_request
    hit = cached(row)
    if hit:
        return hit
    # Single-process budget for the shared OSRM instance, including failed calls.
    with _lock:
        now = time.monotonic()
        if now < _next_request:
            raise Problem(429, "routing_busy", "Retry road directions shortly")
        _next_request = now + 1.1
    stops = [pickup] if row["status"] != "PICKED_UP" else []
    if origin(row):
        stops.insert(0, origin(row))
    stops.append((row["drop_lat"], row["drop_lng"]))
    coords = ";".join(f"{lng:.5f},{lat:.5f}" for lat, lng in stops)
    try:
        response = httpx.get(
            f"{BASE}/route/v1/driving/{coords}",
            params={"geometries": "geojson", "overview": "simplified", "alternatives": "true"},
            headers={"User-Agent": "TomatoLive/1.1 (+https://github.com/omkarrr2533/tomato-live)"},
            timeout=5,
        )
        response.raise_for_status()
        body = response.json()
        if any(point["distance"] > 350 for point in body["waypoints"]):
            raise ValueError("Too far from a mapped road")
        route = min(body["routes"], key=lambda r: r["duration"])
        pause = 45 if row["status"] == "READY" and row["rider_id"] else 0
        result = {
            "geometry": route["geometry"]["coordinates"],
            "distance_m": round(route["distance"]),
            "eta_seconds": max(1, math.ceil(route["duration"]) + pause),
            "via_pickup": len(stops) == 3,
        }
    except (ValueError, TypeError, KeyError, httpx.HTTPError):
        raise Problem(503, "no_route", "Road directions are unavailable") from None
    with _lock:
        _cache[row["id"]] = (time.monotonic(), row["status"], origin(row), result)
        if len(_cache) > 256:
            _cache.popitem(last=False)
    return result
