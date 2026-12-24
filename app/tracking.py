import asyncio
import json
import logging
import math
import time
from collections import defaultdict
from threading import Event, Thread

import psycopg
from fastapi.concurrency import run_in_threadpool

from . import roads
from .security import require


def lookup(conn, oid, user, customer_only=False):
    row = conn.execute("""
        SELECT o.id, o.customer_id, o.restaurant_id, o.rider_id, o.status, o.total,
               o.created_at, o.status_at,
               o.paid_at IS NOT NULL AS paid, o.drop_lat, o.drop_lng,
               EXTRACT(EPOCH FROM clock_timestamp()-o.status_at)::int AS stage_seconds,
               l.lat, l.lng, l.seen_at,
               earth_distance(ll_to_earth(a.lat,a.lng),ll_to_earth(o.drop_lat,o.drop_lng)) AS trip,
               earth_distance(ll_to_earth(l.lat,l.lng),ll_to_earth(a.lat,a.lng)) AS pickup,
               earth_distance(ll_to_earth(l.lat,l.lng),ll_to_earth(o.drop_lat,o.drop_lng)) AS remaining
        FROM orders o JOIN actors a ON o.restaurant_id=a.id
        LEFT JOIN locations l ON l.rider_id=o.rider_id
          AND l.seen_at>statement_timestamp()-interval '60 seconds'
          AND o.status IN ('READY','PICKED_UP')
        WHERE o.id=%s
    """, (oid,)).fetchone()
    require(row, 404, "no_order", "Order does not exist")
    if customer_only:
        user.check("customer", row["customer_id"])
    else:
        require(user.role == "admin" or user.id == row.get(user.role + "_id"),
                403, "forbidden", "This order belongs to a different actor")
    return row


def eta(row):
    # Simple city model, 25% road detour at 5.5 m/s plus stage allowances.
    status = row["status"]
    if status == "DELIVERED":
        return 0
    if status == "CANCELLED" or not row["paid"]:
        return None
    if row["rider_id"] and row["seen_at"] is None:
        return None
    road_eta = roads.cached_eta(row)
    if road_eta is not None:
        return road_eta
    if status == "PICKED_UP":
        metres, wait = row["remaining"], 0
    else:
        metres = row["trip"] + (row["pickup"] or 0)
        allowance = {"PLACED": 900, "ACCEPTED": 720, "READY": 90}[status]
        wait = 45 if row["rider_id"] else max(30, allowance - row["stage_seconds"])
    return max(1, math.ceil(metres * 1.25 / 5.5) + wait)


def view(row):
    result = {k: row[k] for k in ("id", "customer_id", "restaurant_id", "status",
                                  "rider_id", "paid", "total", "created_at", "status_at")}
    result["delivery"] = {"lat": row["drop_lat"], "lng": row["drop_lng"]}
    result["eta_seconds"] = eta(row)
    result["rider_location"] = (
        {"lat": row["lat"], "lng": row["lng"]} if row["seen_at"] is not None else None
    )
    return result


class Gateway:
    """One LISTEN connection per process. Clients never hold a DB connection."""
    def __init__(self, db):
        self.db = db
        self.loop = asyncio.get_running_loop()
        self.watchers = defaultdict(set)
        self.stop = Event()
        self.thread = Thread(target=self.listen, daemon=True, name="tracking")
        self.thread.start()

    def listen(self):
        while not self.stop.is_set():
            try:
                with psycopg.connect(self.db.dsn, autocommit=True, connect_timeout=5) as conn:
                    conn.execute("LISTEN tomato")
                    while not self.stop.is_set():
                        for msg in conn.notifies(timeout=1):
                            self.loop.call_soon_threadsafe(self.wake, msg.payload)
                            if self.stop.is_set():
                                break
            except psycopg.Error:
                logging.exception("Tracking listener reconnecting")
                self.stop.wait(1)

    def wake(self, key):
        for event in self.watchers.get(key, ()):
            event.set()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=6)

    def snapshot(self, oid, user):
        with self.db.transaction() as conn:
            return view(lookup(conn, oid, user, customer_only=True))

    async def stream(self, oid, user):
        key = str(oid)
        changed = asyncio.Event()
        self.watchers[key].add(changed)
        try:
            while time.time() < user.exp:
                changed.clear()
                state = await run_in_threadpool(self.snapshot, oid, user)
                yield "event: tracking\ndata: " + json.dumps(state, default=str) + "\n\n"
                if state["status"] in ("CANCELLED", "DELIVERED"):
                    return
                try:
                    await asyncio.wait_for(changed.wait(), timeout=10)
                except TimeoutError:
                    pass  # Refresh after missed notifications and rider silence.
        finally:
            self.watchers[key].discard(changed)
            if not self.watchers[key]:
                del self.watchers[key]
