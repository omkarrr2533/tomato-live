"""Private, two-device deliveries. Only payment and kitchen acknowledgement are mocked."""
import hashlib
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, Request
from pydantic import Field, UUID4

from . import orders, roads
from .actors import provision
from .db import notify
from .demo import pay_mock
from .models import Input, Item, NewOrder, Point
from .security import Actor, User, require
from .tracking import lookup, view

router = APIRouter(prefix="/api/live", tags=["Device tracking"])


class Invitation(Input):
    invite: UUID4


class Delivery(Invitation):
    pickup: Point
    delivery: Point
    item: Literal["Meal box", "Pizza", "Groceries"]
    amount: int = Field(strict=True, ge=1, le=10_000_000)


def digest(key):
    return hashlib.sha256(key.bytes).digest()


def trip(conn, user):
    require(user.role in {"customer", "rider"}, 403, "forbidden", "Use a delivery session")
    row = conn.execute("""
        SELECT t.rider_id AS invited, o.id, o.status, o.customer_id, o.rider_id,
               o.restaurant_id, a.lat, a.lng, o.items->0->>'name' AS item, o.total
        FROM live_trips t JOIN orders o ON o.id=t.order_id
        JOIN actors a ON a.id=o.restaurant_id
        WHERE (t.customer_id=%s OR t.rider_id=%s) AND t.expires_at>now()
    """, (user.id, user.id)).fetchone()
    require(row, 404, "no_trip", "Delivery unavailable or expired")
    return row


@router.post("/session")
def session(request: Request):
    """Issue a customer token for exactly one private delivery."""
    with request.app.state.db.transaction() as conn:
        customer = provision(conn, request.app.state.settings, "customer", 1, Point(lat=0, lng=0))[0]
        conn.execute("UPDATE actors SET fleet=%s,lat=NULL,lng=NULL WHERE id=%s",
                     (uuid4(), customer["id"]))
        conn.execute("INSERT INTO live_trips(customer_id) VALUES (%s)", (customer["id"],))
        return customer


@router.post("/orders")
def create(body: Delivery, user: User, request: Request,
           key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[\w-]{1,100}$")]):
    """Register a ready-made pickup at a real map pin using the contest mock provider."""
    cfg = request.app.state.settings
    require(15 <= roads.metres((body.pickup.lat, body.pickup.lng),
                               (body.delivery.lat, body.delivery.lng)) <= 50000,
            422, "range", "Choose points between 15 m and 50 km apart")
    with request.app.state.db.transaction() as conn:
        t = conn.execute("""
            SELECT t.order_id,c.fleet FROM live_trips t JOIN actors c ON c.id=t.customer_id
            WHERE t.customer_id=%s AND expires_at>now() FOR UPDATE OF t
        """, (user.id,)).fetchone()
        require(t and user.role == "customer", 403, "forbidden", "Use a private customer session")
        if t["order_id"]:
            previous = trip(conn, user)
            previous_key = conn.execute("SELECT request_key FROM orders WHERE id=%s",
                                        (t["order_id"],)).fetchone()
            require(previous_key["request_key"] == key and
                    (previous["lat"], previous["lng"]) == (body.pickup.lat, body.pickup.lng),
                    409, "already_created", "This session already has a delivery")
            rest = previous["restaurant_id"]
        else:
            rest = provision(conn, cfg, "restaurant", 1, body.pickup)[0]["id"]
            conn.execute("UPDATE actors SET fleet=%s WHERE id=%s", (t["fleet"], rest))
        payload = NewOrder(restaurant_id=rest, delivery=body.delivery,
                           items=[Item(name=body.item, price=body.amount)])
        oid, created = orders.create_order(conn, user, payload, key, demo=True)
        if created:
            pay_mock(conn, oid, payload.total, cfg)
            kitchen = Actor(rest, "restaurant", user.exp)
            orders.transition(conn, kitchen, oid, "ACCEPTED")
            orders.transition(conn, kitchen, oid, "READY")
            # No eligible rider exists yet. Wake the job when the invitation is redeemed.
            conn.execute("UPDATE dispatch_jobs SET due_at=now()+interval '24 hours' WHERE order_id=%s", (oid,))
            conn.execute("UPDATE live_trips SET order_id=%s,invite_hash=%s WHERE customer_id=%s",
                         (oid, digest(body.invite), user.id))
        return {"order_id": oid}


@router.post("/join")
def join(body: Invitation, request: Request):
    """Redeem a single-use link. No coordinates or bearer tokens in request URLs."""
    with request.app.state.db.transaction() as conn:
        t = conn.execute("""
            SELECT t.customer_id,t.order_id,c.fleet FROM live_trips t
            JOIN actors c ON c.id=t.customer_id JOIN orders o ON o.id=t.order_id
            WHERE t.invite_hash=%s AND t.expires_at>now() AND t.rider_id IS NULL
              AND o.status='READY' AND o.rider_id IS NULL FOR UPDATE OF t,o
        """, (digest(body.invite),)).fetchone()
        require(t, 410, "invite_used", "This link has expired, was used or was cancelled")
        rider = provision(conn, request.app.state.settings, "rider", 1, Point(lat=0, lng=0), 1)[0]
        conn.execute("UPDATE actors SET fleet=%s,lat=NULL,lng=NULL WHERE id=%s",
                     (t["fleet"], rider["id"]))
        conn.execute("UPDATE live_trips SET rider_id=%s,invite_hash=NULL WHERE customer_id=%s",
                     (rider["id"], t["customer_id"]))
        conn.execute("UPDATE dispatch_jobs SET due_at=now() WHERE order_id=%s", (t["order_id"],))
        notify(conn, t["order_id"])
        return rider


@router.get("/state")
def state(user: User, request: Request):
    with request.app.state.db.transaction() as conn:
        t = trip(conn, user)
        result = {"id": t["id"], "pickup": {"lat": t["lat"], "lng": t["lng"]},
                  "item": t["item"], "total": t["total"], "joined": bool(t["invited"]),
                  "status": t["status"], "radius_m": request.app.state.settings.radius_m}
        if user.role == "customer" or t["rider_id"] == user.id:
            result.update(view(lookup(conn, t["id"], user)))
        return result


def check_ping(conn, rider):
    row = conn.execute("""
        SELECT o.status,t.expires_at>now() AS active FROM live_trips t
        JOIN orders o ON t.order_id=o.id WHERE t.rider_id=%s FOR UPDATE OF o
    """, (rider,)).fetchone()
    if row:
        require(row["active"] and row["status"] in ("READY","PICKED_UP"),
                410, "ended", "Sharing has ended")


@router.delete("/location")
def stop(user: User, request: Request):
    with request.app.state.db.transaction() as conn:
        t = trip(conn, user)
        require(user.role == "rider", 403, "forbidden", "Only a rider can stop sharing")
        conn.execute("DELETE FROM locations WHERE rider_id=%s", (user.id,))
        notify(conn, t["id"])
        return {"online": False}


@router.post("/cancel")
def cancel(user: User, request: Request):
    """The pickup organizer can withdraw a private pickup before collection."""
    with request.app.state.db.transaction() as conn:
        t = trip(conn, user)
        require(user.role == "customer", 403, "forbidden", "Only the organizer can cancel")
        orders.transition(conn, Actor(t["restaurant_id"], "restaurant", user.exp),
                          t["id"], "CANCELLED")
        conn.execute("DELETE FROM locations WHERE rider_id=%s", (t["invited"],))
        return {"status": "CANCELLED"}


@router.get("/route")
def route(user: User, request: Request):
    """Road directions for the participants only, using trusted database coordinates."""
    with request.app.state.db.transaction() as conn:
        t = trip(conn, user)
        row = lookup(conn, t["id"], user)
        require(row["status"] in ("READY", "PICKED_UP") and
                (not row["rider_id"] or row["seen_at"] is not None),
                409, "no_location", "No active journey with fresh GPS")
    return roads.directions(row, (t["lat"], t["lng"]))


def purge(db):
    """Remove expired private trips in small batches. Other fleets are untouched."""
    with db.transaction() as conn:
        rows = conn.execute("""
            SELECT t.customer_id,t.rider_id,t.order_id,o.restaurant_id
            FROM live_trips t LEFT JOIN orders o ON t.order_id=o.id
            WHERE expires_at<=now() ORDER BY expires_at LIMIT 100 FOR UPDATE OF t SKIP LOCKED
        """).fetchall()
        if not rows:
            return
        actors = [r[k] for r in rows for k in ("customer_id","rider_id","restaurant_id") if r[k]]
        oids = [r["order_id"] for r in rows if r["order_id"]]
        conn.execute("DELETE FROM live_trips WHERE customer_id=ANY(%s)", (actors,))
        conn.execute("DELETE FROM dispatch_jobs WHERE order_id=ANY(%s::uuid[])", (oids,))
        conn.execute("DELETE FROM offers WHERE order_id=ANY(%s::uuid[])", (oids,))
        conn.execute("DELETE FROM payments WHERE order_id=ANY(%s::uuid[])", (oids,))
        conn.execute("DELETE FROM orders WHERE id=ANY(%s::uuid[])", (oids,))
        conn.execute("DELETE FROM rate_buckets WHERE actor_id=ANY(%s)", (actors,))
        conn.execute("DELETE FROM locations WHERE rider_id=ANY(%s)", (actors,))
        conn.execute("DELETE FROM rider_slots WHERE rider_id=ANY(%s)", (actors,))
        conn.execute("DELETE FROM actors WHERE id=ANY(%s)", (actors,))
