"""Provision identities through the evaluation hook or a trusted shell only."""
import argparse

from .config import Settings
from .db import Database
from .models import Point
from .security import issue


def provision(conn, settings, role, count, near, capacity=None):
    rows = conn.execute("""
        INSERT INTO actors(role, lat, lng, capacity)
        SELECT %s, %s, %s, %s FROM generate_series(1, %s::int)
        RETURNING id
    """, (role, near.lat, near.lng, capacity, count)).fetchall()
    ids = [row["id"] for row in rows]
    if role == "rider" and ids:
        conn.execute("""
            INSERT INTO rider_slots(rider_id, slot)
            SELECT id, s FROM unnest(%s::uuid[]) AS id
            CROSS JOIN generate_series(1, %s::int) AS s
        """, (ids, capacity))
    return [
        {"id": uid, "token": issue(settings, uid, role),
         **({"capacity": capacity} if role == "rider" else {})} for uid in ids
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["customer", "restaurant", "rider", "admin"])
    parser.add_argument("--lat", type=float, default=0)
    parser.add_argument("--lng", type=float, default=0)
    parser.add_argument("--capacity", type=int, choices=range(1, 11), default=2)
    args = parser.parse_args()
    cfg = Settings.load()
    db = Database(cfg.dsn)
    db.initialize()
    with db.transaction() as connection:
        actor = provision(connection, cfg, args.role, 1, Point(lat=args.lat, lng=args.lng),
                          args.capacity if args.role == "rider" else None)[0]
    print(actor["id"], actor["token"])
