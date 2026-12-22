"""Opt-in demo. A guest may simulate only their own isolated, synthetic orders."""
import hmac
import math
import time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request
from pydantic import Field

from . import dispatch, orders
from .actors import provision
from .models import Input, Item, NewOrder, Payment, Point, Webhook
from .security import Actor, User, require, verify_signature

# Screen coordinates on the schematic map, expressed as real pings in the API.
TRUNK = [(113, 351), (197, 321), (242, 343), (297, 323), (271, 254),
         (385, 213), (439, 237), (505, 210), (537, 151)]
ROUTES = {
    "home": TRUNK + [(619, 151), (665, 105)],
    "office": TRUNK + [(637, 151), (691, 205)],
}
MENU = {"Margherita pizza": 34900, "Garlic bread": 12900,
        "Pesto pasta": 27900, "Lime soda": 8900}


def point(x, y):
    return Point(lat=18.543 - (y - 240) * 0.000045,
                 lng=73.903 + (x - 400) * 0.0000475)


def along(route, fraction):
    segments = list(zip(route, route[1:]))
    lengths = [math.dist(a, b) for a, b in segments]
    left = max(0, min(1, fraction)) * sum(lengths)
    for (a, b), length in zip(segments, lengths):
        if left <= length:
            return point(*(u + (v-u)*left/length for u, v in zip(a, b)))
        left -= length
    return point(*route[-1])


def enabled(request: Request):
    require(request.app.state.settings.demo, 404, "disabled", "Interactive demo is disabled")


router = APIRouter(prefix="/api/demo", tags=["Interactive demo"], dependencies=[Depends(enabled)])


class Checkout(Input):
    item: Literal["Margherita pizza", "Garlic bread", "Pesto pasta", "Lime soda"]
    quantity: int = Field(ge=1, le=5, strict=True)
    destination: Literal["home", "office"]


def guest(conn, user):
    require(user.role == "customer" and conn.execute("""
        SELECT 1 FROM actors WHERE id=%s AND fleet=id AND role='customer' FOR UPDATE
    """, (user.id,)).fetchone(), 403, "demo_only", "Use your demo session")


def pay_mock(conn, oid, total, cfg):
    event = Webhook(id="demo-" + str(oid), type="payment.succeeded",
                    data=Payment(order_id=oid, amount=total))
    raw = event.model_dump_json().encode()
    ts = str(int(time.time()))
    mac = hmac.digest(cfg.webhook_secret.encode(), ts.encode() + b"." + raw, "sha256").hex()
    verify_signature(raw, f"t={ts},v1={mac}", cfg.webhook_secret)
    orders.record_payment(conn, event)


def checkout(conn, cfg, user, body, key, sample=False):
    # A single guest lock serializes retries before any new identities are allocated.
    guest(conn, user)
    item = Item(name=body.item, quantity=body.quantity, price=MENU[body.item])
    previous = conn.execute("""
        SELECT o.id,o.items,d.destination FROM orders o JOIN demo_orders d ON d.order_id=o.id
        WHERE customer_id=%s AND request_key=%s
    """, (user.id, key)).fetchone()
    if previous:
        require(previous["items"] == [item.model_dump()] and
                previous["destination"] == body.destination, 409, "key_reused",
                "Idempotency-Key already used with different details")
        return previous["id"]
    count = conn.execute("""
        SELECT count(*) AS total, count(*) FILTER (WHERE status NOT IN
            ('CANCELLED','DELIVERED')) AS active FROM orders WHERE customer_id=%s
    """, (user.id,)).fetchone()
    require(count["total"] < 50 and count["active"] < 5, 429, "demo_limit",
            "Demo limit reached. Finish an active delivery before placing another.")
    route = ROUTES[body.destination]
    origin = point(*route[0])
    rest = provision(conn, cfg, "restaurant", 1, origin)[0]["id"]
    rider = provision(conn, cfg, "rider", 1, origin, 1)[0]["id"]
    conn.execute("UPDATE actors SET fleet=%s WHERE id IN (%s,%s)", (uuid4(), rest, rider))
    dispatch.ping(conn, rider, origin)
    payload = NewOrder(restaurant_id=rest, delivery=point(*route[-1]), items=[item])
    oid, _ = orders.create_order(conn, user, payload, key, demo=True)
    conn.execute("INSERT INTO demo_orders VALUES (%s,%s,%s,%s)",
                 (oid, rider, body.destination, sample))
    pay_mock(conn, oid, payload.total, cfg)
    kitchen = Actor(rest, "restaurant", user.exp)
    orders.transition(conn, kitchen, oid, "ACCEPTED")
    if sample:
        orders.transition(conn, kitchen, oid, "READY")
    return oid


@router.post("/session")
def session(request: Request):
    """Open a private sample journey. Only the customer token leaves the server."""
    cfg = request.app.state.settings
    with request.app.state.db.transaction() as conn:
        account = provision(conn, cfg, "customer", 1, point(0, 0))[0]
        conn.execute("UPDATE actors SET fleet=id WHERE id=%s", (account["id"],))
        customer = Actor(account["id"], "customer", int(time.time()) + 86400)
        sample = Checkout(item="Margherita pizza", quantity=1, destination="home")
        oid = checkout(conn, cfg, customer, sample, "sample", sample=True)
        return {"token": account["token"], "order_id": oid}


@router.post("/orders", status_code=201)
def place(body: Checkout, user: User, request: Request,
          key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[\w-]{1,100}$")]):
    with request.app.state.db.transaction() as conn:
        return {"order_id": checkout(conn, request.app.state.settings, user, body, key)}


def advance(conn, row, finish):
    oid, rider = row["id"], row["rider_id"]
    route = ROUTES[row["destination"]]
    order = orders.lock_order(conn, oid)
    state = order["status"]
    if state in ("CANCELLED", "DELIVERED"):
        return
    now = conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]
    age = (now - order["status_at"]).total_seconds()
    if state == "ACCEPTED" and age >= 10:
        orders.transition(conn, Actor(order["restaurant_id"], "restaurant", 0), oid, "READY")
    if state != "PICKED_UP":
        dispatch.ping(conn, rider, point(*route[0]))
        if state != "READY":
            return
        matches = dispatch.pending(conn, rider)
        if not matches or matches[0]["order_id"] != oid:
            return
        dispatch.accept(conn, rider, matches[0]["offer_id"])
        orders.transition(conn, Actor(rider, "rider", 0), oid, "PICKED_UP")
        age = 0
    # The welcome journey opens partway along the route.
    progress = 1 if finish else (0.46 if row["sample"] else 0) + age / 720
    dispatch.ping(conn, rider, along(route, progress))
    if progress >= 1:
        orders.transition(conn, Actor(rider, "rider", 0), oid, "DELIVERED")


@router.post("/tick")
def tick(request: Request, user: User):
    """While a guest is online, simulate five-second pings and restaurant actions."""
    with request.app.state.db.transaction() as conn:
        guest(conn, user)
        active = conn.execute("""
            SELECT o.id,d.* FROM orders o JOIN demo_orders d ON d.order_id=o.id
            WHERE o.customer_id=%s AND o.status IN ('ACCEPTED','READY','PICKED_UP')
            ORDER BY o.id
        """, (user.id,)).fetchall()
        for row in active:
            advance(conn, row, False)
        return {"active": len(active)}


@router.post("/orders/{oid}/finish")
def finish(oid: UUID, user: User, request: Request):
    with request.app.state.db.transaction() as conn:
        guest(conn, user)
        row = conn.execute("""
            SELECT o.id,d.* FROM orders o JOIN demo_orders d ON d.order_id=o.id
            WHERE o.id=%s AND o.customer_id=%s AND o.status='PICKED_UP'
        """, (oid, user.id)).fetchone()
        require(row, 409, "not_in_transit", "Only your in-transit demo can finish")
        advance(conn, row, True)
        return {"delivered": True}


@router.get("/orders")
def history(user: User, request: Request):
    with request.app.state.db.transaction() as conn:
        guest(conn, user)
        rows = conn.execute("""
            SELECT o.id,o.items,o.total,o.status,o.created_at,d.destination,
                (SELECT jsonb_object_agg(status,occurred_at) FROM order_events e
                 WHERE e.order_id=o.id) AS events
            FROM orders o JOIN demo_orders d ON d.order_id=o.id
            WHERE o.customer_id=%s ORDER BY o.created_at DESC LIMIT 50
        """, (user.id,)).fetchall()
        return {"orders": rows, "menu": MENU, "routes": ROUTES}
