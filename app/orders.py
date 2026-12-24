import hashlib
import json

from psycopg.types.json import Jsonb

from .db import notify
from .security import require


def create_order(conn, user, payload, key, *, demo=False):
    user.check("customer")
    require(user.role == "customer", 403, "customer_only", "Use a customer identity")
    body = payload.model_dump(mode="json")
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    restaurant = conn.execute(
        """SELECT 1 FROM actors r JOIN actors c ON c.id=%s
           WHERE r.id=%s AND r.role='restaurant' AND c.role='customer'
           AND (r.fleet IS NOT NULL)=%s AND (c.fleet IS NOT NULL)=%s""",
        (user.id, payload.restaurant_id, demo, demo),
    ).fetchone()
    require(restaurant, 404, "no_restaurant", "Restaurant does not exist")
    row = conn.execute("""
        INSERT INTO orders (customer_id,restaurant_id,drop_lat,drop_lng,total,items,
                            request_key,request_hash)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (customer_id,request_key) DO NOTHING RETURNING id
    """, (user.id, payload.restaurant_id, payload.delivery.lat, payload.delivery.lng,
          payload.total, Jsonb(body["items"]), key, digest)).fetchone()
    if row:
        conn.execute("INSERT INTO order_events(order_id,status) VALUES (%s,'PLACED')",
                     (row["id"],))
        return row["id"], True
    old = conn.execute("""
        SELECT id,request_hash FROM orders WHERE customer_id=%s AND request_key=%s
    """, (user.id, key)).fetchone()
    require(old["request_hash"] == digest, 409, "key_reused",
            "Idempotency-Key already used with different order details")
    return old["id"], False


def lock_order(conn, oid):
    row = conn.execute("SELECT * FROM orders WHERE id=%s FOR UPDATE", (oid,)).fetchone()
    require(row, 404, "no_order", "Order does not exist")
    return row


def record_payment(conn, event):
    order = lock_order(conn, event.data.order_id)
    require(order["total"] == event.data.amount, 409, "amount_mismatch",
            "Payment does not match the order total")
    require(order["status"] == "PLACED" and order["paid_at"] is None,
            409, "payment_conflict", "Order already paid or closed")
    inserted = conn.execute("""
        INSERT INTO payments(event_id,order_id,amount) VALUES (%s,%s,%s)
        ON CONFLICT DO NOTHING RETURNING event_id
    """, (event.id, order["id"], order["total"])).fetchone()
    require(inserted, 409, "event_replayed", "Payment event already processed")
    conn.execute("UPDATE orders SET paid_at=clock_timestamp() WHERE id=%s", (order["id"],))
    notify(conn, order["id"])


STEPS = {
    "ACCEPTED": ("PLACED", "restaurant"),
    "READY": ("ACCEPTED", "restaurant"),
    "PICKED_UP": ("READY", "rider"),
    "DELIVERED": ("PICKED_UP", "rider"),
}


def transition(conn, user, oid, target):
    row = lock_order(conn, oid)
    current = row["status"]
    if target == "CANCELLED":
        if user.role == "customer":
            user.check("customer", row["customer_id"])
            allowed = {"PLACED", "ACCEPTED"}
        else:
            user.check("restaurant", row["restaurant_id"])
            allowed = {"PLACED", "ACCEPTED", "READY"}
        require(current in allowed, 409, "cannot_cancel", "Cancellation window closed")
    else:
        require(target in STEPS, 409, "bad_transition", "Cannot return to PLACED")
        source, role = STEPS[target]
        user.check(role, row[role + "_id"])
        require(current == source, 409, "bad_transition", f"Expected {source}, got {current}")
        require(row["paid_at"], 409, "unpaid", "Payment must succeed first")
        if role == "rider":
            require(row["rider_id"], 409, "unassigned", "Awaiting a rider")
    conn.execute("UPDATE orders SET status=%s, status_at=clock_timestamp() WHERE id=%s",
                 (target, oid))
    conn.execute("INSERT INTO order_events(order_id,status) VALUES (%s,%s)", (oid, target))
    if target == "READY":
        conn.execute("INSERT INTO dispatch_jobs(order_id) VALUES (%s)", (oid,))
    if target in {"CANCELLED", "DELIVERED"}:
        if row["rider_id"]:
            conn.execute("""
                DELETE FROM locations l USING live_trips t
                WHERE l.rider_id=t.rider_id AND t.order_id=%s
            """, (oid,))
        conn.execute("DELETE FROM dispatch_jobs WHERE order_id=%s", (oid,))
        conn.execute("""
            UPDATE offers SET state=%s WHERE order_id=%s AND state IN ('PENDING','ACCEPTED')
        """, ("COMPLETED" if target == "DELIVERED" else "CANCELLED", oid))
    notify(conn, oid)
