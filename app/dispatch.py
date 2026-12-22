"""An at-least-once queue with order-first locking for every writer."""
import logging
from threading import Event, Thread

from .db import notify
from .orders import lock_order
from .security import require

log = logging.getLogger(__name__)

# Earth box is indexable. Exact distance eliminates the corners of the box.
# Materialize positions once per rider, not once per slot. Chord distance (<->)
# orders points on a sphere exactly like arc distance within our search radius.
NEAREST = """
    WITH origin AS MATERIALIZED (
        SELECT ll_to_earth(%s,%s) AS p, %s::float8 AS radius
    ), nearby AS MATERIALIZED (
        SELECT l.rider_id, ll_to_earth(l.lat,l.lng) AS pos
        FROM origin CROSS JOIN locations l JOIN actors r ON r.id=l.rider_id
        WHERE l.seen_at > statement_timestamp() - interval '60 seconds'
          AND r.fleet IS NOT DISTINCT FROM %s::uuid
          AND earth_box(p,radius) @> ll_to_earth(l.lat,l.lng)
    ), compatible AS MATERIALIZED (
        SELECT DISTINCT a.rider_id FROM orders a JOIN orders b
          ON a.restaurant_id=b.restaurant_id
        WHERE b.id=%s AND a.status='READY' AND a.rider_id IS NOT NULL
          AND earth_distance(ll_to_earth(a.drop_lat,a.drop_lng),
                             ll_to_earth(b.drop_lat,b.drop_lng))<=1000
    )
    SELECT s.rider_id,s.slot
    FROM origin CROSS JOIN nearby n JOIN rider_slots s ON s.rider_id=n.rider_id
    LEFT JOIN compatible c ON c.rider_id=s.rider_id
    WHERE earth_distance(p,n.pos)<=radius
      AND NOT EXISTS (
          SELECT 1 FROM offers f WHERE f.rider_id=s.rider_id AND f.slot=s.slot
          AND f.state IN ('PENDING','ACCEPTED'))
      AND NOT EXISTS (
          SELECT 1 FROM offers f WHERE f.order_id=%s AND f.rider_id=s.rider_id
          AND f.expires_at > statement_timestamp() - interval '60 seconds')
    ORDER BY p <-> n.pos, (c.rider_id IS NOT NULL) DESC, s.rider_id, s.slot
    LIMIT 1 FOR UPDATE OF s SKIP LOCKED
"""


def dispatch_one(db, radius):
    with db.transaction() as conn:
        row = conn.execute("""
            SELECT o.id,a.lat,a.lng,a.fleet FROM dispatch_jobs j
            JOIN orders o ON o.id=j.order_id
            JOIN actors a ON a.id=o.restaurant_id
            WHERE j.due_at <= statement_timestamp() AND o.status='READY'
                AND o.rider_id IS NULL
            ORDER BY j.due_at, o.id LIMIT 1 FOR UPDATE OF o SKIP LOCKED
        """).fetchone()
        if not row:
            return False
        oid = row["id"]
        conn.execute("""
            UPDATE offers SET state='EXPIRED' WHERE order_id=%s
            AND state='PENDING' AND expires_at<=clock_timestamp()
        """, (oid,))
        args = (row["lat"], row["lng"], radius, row["fleet"], oid, oid)
        slot = conn.execute(NEAREST, args).fetchone()
        if not slot:
            conn.execute("""
                UPDATE dispatch_jobs SET due_at=clock_timestamp()+interval '1 second'
                WHERE order_id=%s
            """, (oid,))
        else:
            offer = conn.execute("""
                INSERT INTO offers(order_id,rider_id,slot) VALUES (%s,%s,%s)
                ON CONFLICT DO NOTHING RETURNING expires_at
            """, (oid, slot["rider_id"], slot["slot"])).fetchone()
            if offer is None:
                # A competing transaction committed after the candidate read.
                # Leave this job due, releasing locks before the next attempt.
                return True
            conn.execute("UPDATE dispatch_jobs SET due_at=%s WHERE order_id=%s",
                         (offer["expires_at"], oid))
        return True


class Workers:
    def __init__(self, db, settings):
        self.db, self.radius = db, settings.radius_m
        self.stop = Event()
        self.threads = [
            Thread(target=self.run, daemon=True, name=f"dispatch-{n}")
            for n in range(settings.workers)
        ]

    def run(self):
        while not self.stop.is_set():
            try:
                if not dispatch_one(self.db, self.radius):
                    self.stop.wait(0.2)
            except Exception:
                log.exception("Dispatch transaction failed, retrying")
                self.stop.wait(1)

    def start(self):
        for thread in self.threads:
            thread.start()

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(timeout=6)


def ping(conn, uid, point):
    conn.execute("""
        INSERT INTO locations(rider_id,lat,lng) VALUES (%s,%s,%s)
        ON CONFLICT(rider_id) DO UPDATE SET
            lat=excluded.lat, lng=excluded.lng, seen_at=clock_timestamp()
    """, (uid, point.lat, point.lng))
    conn.execute("""
        SELECT pg_notify('tomato',id::text) FROM orders
        WHERE rider_id=%s AND status IN ('READY','PICKED_UP')
    """, (uid,))


def pending(conn, uid):
    return conn.execute("""
        SELECT id AS offer_id,order_id,expires_at FROM offers
        WHERE rider_id=%s AND state='PENDING' AND expires_at>clock_timestamp()
        ORDER BY expires_at
    """, (uid,)).fetchall()


def accept(conn, uid, offer_id):
    offer = conn.execute("SELECT order_id FROM offers WHERE id=%s AND rider_id=%s",
                         (offer_id, uid)).fetchone()
    require(offer, 404, "no_offer", "Offer does not exist for this rider")
    oid = offer["order_id"]
    order = lock_order(conn, oid)
    require(order["status"] == "READY" and order["rider_id"] is None,
            409, "offer_closed", "Order is no longer available")
    # Clock is checked after acquiring the order lock, even if the worker is down.
    claim = conn.execute("""
        UPDATE offers SET state='ACCEPTED' WHERE id=%s AND state='PENDING'
          AND expires_at>clock_timestamp()
          AND EXISTS (SELECT 1 FROM locations WHERE rider_id=%s
                      AND seen_at > clock_timestamp() - interval '60 seconds')
        RETURNING order_id
    """, (offer_id, uid)).fetchone()
    require(claim, 409, "offer_unavailable", "Offer expired or rider offline")
    conn.execute("UPDATE orders SET rider_id=%s WHERE id=%s", (uid, oid))
    conn.execute("DELETE FROM dispatch_jobs WHERE order_id=%s", (oid,))
    notify(conn, oid)
    return oid


def route(conn, uid):
    # For two nearby drops sharing a kitchen, the inter-drop leg is symmetric.
    # Going to the nearer door first minimizes total straight-line distance.
    rows = conn.execute("""
        SELECT o.id, o.status, o.restaurant_id, o.drop_lat, o.drop_lng, a.lat,a.lng,
               earth_distance(ll_to_earth(a.lat,a.lng),
                              ll_to_earth(o.drop_lat,o.drop_lng)) AS metres
        FROM orders o JOIN actors a ON a.id=o.restaurant_id
        WHERE o.rider_id=%s AND o.status IN ('READY','PICKED_UP')
        ORDER BY o.created_at,o.id
    """, (uid,)).fetchall()
    runs = []
    while rows:
        first = rows.pop(0)
        group = [first]
        for i, other in enumerate(rows):
            if first["restaurant_id"] == other["restaurant_id"]:
                near = conn.execute("""
                    SELECT earth_distance(ll_to_earth(%s,%s),ll_to_earth(%s,%s))<=1000 AS ok
                """, (first["drop_lat"], first["drop_lng"],
                      other["drop_lat"], other["drop_lng"])).fetchone()
                if near["ok"]:
                    group.append(rows.pop(i))
                    break
        stops = []
        pickups = [o["id"] for o in group if o["status"] == "READY"]
        if pickups:
            stops.append({"kind": "pickup", "restaurant_id": first["restaurant_id"],
                          "lat": first["lat"], "lng": first["lng"],
                          "orders": pickups})
        for row in sorted(group, key=lambda o: o["metres"]):
            stops.append({"kind": "delivery", "order_id": row["id"],
                          "lat": row["drop_lat"], "lng": row["drop_lng"]})
        runs.append({"batched": len(group) == 2, "stops": stops})
    return {"routes": runs}
