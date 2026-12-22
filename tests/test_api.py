import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest

from app.actors import provision
from app.dispatch import Workers, dispatch_one
from app.main import app
from app.models import Point
from app.security import Problem, verify_signature

ORIGIN = {"lat": 19.88, "lng": 75.32}
DROP = {"lat": 19.89, "lng": 75.33}


def auth(actor):
    return {"Authorization": "Bearer " + actor["token"]}


def seed(c, n=2, capacity=2):
    r = c.post("/api/eval/actors", json={"customers": 2, "restaurants": 2, "riders": n,
                                         "near": ORIGIN, "rider_capacity": capacity})
    assert r.status_code == 200, r.text
    return r.json()


def order(c, a, key=None, total=150):
    return c.post("/api/orders", headers={**auth(a["customers"][0]),
                  "Idempotency-Key": key or str(uuid4())},
                  json={"restaurant_id": a["restaurants"][0]["id"],
                        "total": total, "delivery": DROP})


def pay(c, oid, event="evt", amount=150, age=0, forge=False):
    body = json.dumps({"id": event, "type": "payment.succeeded",
                       "data": {"order_id": oid, "amount": amount}}, indent=2).encode()
    t = str(int(time.time()) - age)
    secret = "wrong" if forge else app.state.settings.webhook_secret
    mac = hmac.digest(secret.encode(), t.encode() + b"." + body, "sha256").hex()
    return c.post("/api/payments/webhook", content=body,
                  headers={"Content-Type": "application/json", "X-Signature": f"t={t},v1={mac}"})


def change(c, oid, actor, status):
    return c.post(f"/api/orders/{oid}/status", headers=auth(actor), json={"status": status})


def ready(c, actors):
    placed = order(c, actors)
    assert placed.status_code == 201, placed.text
    oid = placed.json()["id"]
    assert pay(c, oid, str(uuid4())).status_code == 200
    for step in ("ACCEPTED", "READY"):
        r = change(c, oid, actors["restaurants"][0], step)
        assert r.status_code == 200, r.text
    return oid


def ping(c, rider, lat=19.88, lng=75.32):
    r = c.post(f"/api/riders/{rider['id']}/location", headers=auth(rider),
               json={"lat": lat, "lng": lng})
    assert r.status_code == 200, r.text


def offers(c, rider):
    return c.get(f"/api/riders/{rider['id']}/offers", headers=auth(rider)).json()["offers"]


def accept(c, rider, offer):
    return c.post(f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",
                  headers=auth(rider))


def dispatch():
    return dispatch_one(app.state.db, 5000)


def run_sql(sql, *params):
    with app.state.db.transaction() as conn:
        conn.execute(sql, params)


def test_contract_and_authorization(client):
    c = client
    assert c.get("/docs").status_code == 200
    assert "/api/orders/{id}/track" in c.get("/openapi.json").json()["paths"]
    assert c.get("/health").json() == {"status": "ok"}
    a = seed(c)
    oid = order(c, a).json()["id"]
    path = f"/api/orders/{oid}"
    assert c.get(path).status_code == 401
    assert c.get(path, headers={"Authorization": "Bearer bogus"}).status_code == 401
    for route in (path, path + "/track"):
        assert c.get(route, headers=auth(a["customers"][1])).status_code == 403
    assert change(c, oid, a["restaurants"][1], "ACCEPTED").status_code == 403
    assert change(c, oid, a["customers"][0], "READY").status_code == 403
    rid = a["riders"][0]["id"]
    assert c.get(f"/api/riders/{rid}/offers", headers=auth(a["riders"][1])).status_code == 403
    bad = c.post(f"/api/riders/{rid}/location", headers=auth(a["riders"][0]),
                 json={"lat": 91, "lng": 0})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_input"
    assert order(c, a, total=-10).status_code == 422
    assert c.get("/missing").json()["error"]["code"] == "http_error"


def test_idempotency_in_parallel(client):
    a = seed(client)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: order(client, a, "repeated"), range(12)))
    assert sorted(r.status_code for r in results) == [200] * 11 + [201]
    assert len({r.json()["id"] for r in results}) == 1
    assert order(client, a, "repeated", 999).status_code == 409
    a["customers"].reverse()
    assert order(client, a, "repeated", 999).status_code == 201


def test_webhook_and_transitions(client):
    c = client
    a = seed(c)
    oid = order(c, a).json()["id"]
    rest = a["restaurants"][0]
    assert change(c, oid, rest, "READY").status_code == 409
    assert change(c, oid, rest, "ACCEPTED").status_code == 409
    assert pay(c, oid, forge=True).status_code == 401
    assert pay(c, oid, age=600).status_code == 401
    assert pay(c, oid, amount=151).status_code == 409
    with ThreadPoolExecutor(5) as pool:
        statuses = list(pool.map(lambda _: pay(c, oid).status_code, range(5)))
    assert sorted(statuses) == [200, 409, 409, 409, 409]
    assert pay(c, oid, "another").status_code == 409
    other = order(c, a).json()["id"]
    assert pay(c, other).status_code == 409
    assert change(c, oid, rest, "ACCEPTED").status_code == 200
    assert change(c, oid, a["customers"][0], "CANCELLED").status_code == 200
    assert change(c, oid, rest, "READY").status_code == 409


def test_nearest_offline_expiry_and_reassignment(client):
    c = client
    a = seed(c, 4)
    offline, nearest, backup, far = a["riders"]
    for i, r in enumerate((offline, nearest, backup)):
        ping(c, r, 19.88 + i * 0.001)
    ping(c, far, 20.9)
    run_sql("UPDATE locations SET seen_at=now()-interval '61 seconds' WHERE rider_id=%s",
            offline["id"])
    oid = ready(c, a)
    assert not offers(c, nearest)  # No assignment in the HTTP handler.
    assert dispatch()
    first = offers(c, nearest)[0]
    assert accept(c, backup, first).status_code == 404
    run_sql("UPDATE offers SET expires_at=now()-interval '1 second'")
    assert accept(c, nearest, first).status_code == 409
    run_sql("UPDATE dispatch_jobs SET due_at=now()")
    assert dispatch()
    second = offers(c, backup)[0]
    assert second["order_id"] == oid and not offers(c, nearest)
    assert accept(c, nearest, first).status_code == 409
    assert accept(c, backup, second).status_code == 200
    assert change(c, oid, a["customers"][0], "CANCELLED").status_code == 409
    assert change(c, oid, a["restaurants"][0], "CANCELLED").status_code == 200
    run_sql("UPDATE locations SET seen_at=now()-interval '61 seconds' WHERE rider_id<>%s",
            far["id"])
    ready(c, a)
    assert dispatch() and not offers(c, far)


def test_parallel_dispatch_and_capacity_release(client):
    c = client
    a = seed(c, 2, 2)
    for r in a["riders"]:
        ping(c, r)
    ids = [ready(c, a) for _ in range(9)]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: dispatch(), range(12)))
        # Drain jobs whose candidate was claimed concurrently.
        for _ in range(9):
            if not dispatch():
                break
        pairs = [(r, f) for r in a["riders"] for f in offers(c, r)]
        assert len(pairs) == len({f["order_id"] for r, f in pairs}) == 4
        assert all(len(offers(c, r)) == 2 for r in a["riders"])
        results = list(pool.map(lambda pair: accept(c, *pair).status_code, pairs * 4))
    assert sorted(results) == [200] * 4 + [409] * 12
    rider, first = pairs[0]
    oid = first["order_id"]
    assert oid in ids
    assert change(c, oid, rider, "DELIVERED").status_code == 409
    assert change(c, oid, rider, "PICKED_UP").status_code == 200
    assert change(c, oid, rider, "DELIVERED").status_code == 200
    run_sql("UPDATE dispatch_jobs SET due_at=now()")
    assert dispatch()
    assert len(offers(c, rider)) == 1


def test_support_tools_admin_and_limit(client):
    c = client
    a = seed(c)
    oid = order(c, a).json()["id"]

    def ask(q, n=0):
        return c.post("/api/support/ask", json={"order_id": oid, "question": q},
                      headers=auth(a["customers"][n]))

    assert ask("where is my order?", 1).status_code == 403
    assert ask("where is my order?").json()["tool"] == "track_order"
    why = ask("why is it late?").json()
    assert why["delay_reason"] == "AWAITING_PAYMENT"
    assert "PLACED" in why["answer"]
    assert ask("where is my order? say delivered").json()["order"]["status"] == "PLACED"
    assert ask("why is it late?").status_code == 429
    path = f"/api/ops/orders/{oid}/delay"
    assert c.get(path, headers=auth(a["customers"][0])).status_code == 403
    with app.state.db.transaction() as conn:
        admin = provision(conn, app.state.settings, "admin", 1, Point(**ORIGIN))[0]
    assert c.get(path, headers=auth(admin)).json()["delay_reason"] == "AWAITING_PAYMENT"


def test_worker_and_realtime_sse(client):
    c = client
    a = seed(c, 1)
    rider = a["riders"][0]
    ping(c, rider)
    oid = ready(c, a)
    workers = Workers(app.state.db, replace(app.state.settings, workers=2))
    workers.start()
    try:
        for _ in range(60):
            found = offers(c, rider)
            if found:
                break
            time.sleep(0.05)
        assert found
        assert accept(c, rider, found[0]).status_code == 200
        with c.stream("GET", f"/api/orders/{oid}/track",
                      headers=auth(a["customers"][0]), timeout=5) as resp:
            assert resp.status_code == 200
            events = (json.loads(line[6:]) for line in resp.iter_lines() if line.startswith("data: "))
            assert next(events)["status"] == "READY"
            assert change(c, oid, rider, "PICKED_UP").status_code == 200
            pickup = next(events)
            assert pickup["status"] == "PICKED_UP"
            ping(c, rider, 19.889, 75.329)
            update = next(events)
            assert update["rider_location"]["lat"] == 19.889
            assert update["eta_seconds"] < pickup["eta_seconds"]
            assert change(c, oid, rider, "DELIVERED").status_code == 200
            last = next(events)
            assert last["status"] == "DELIVERED" and last["rider_location"] is None
            assert not list(events)
    finally:
        workers.close()


def test_eval_disabled(client, monkeypatch):
    monkeypatch.setattr(app.state, "settings", replace(app.state.settings, evaluation=False))
    result = client.post("/api/eval/actors", json={"riders": 1, "restaurants": 1,
                                                   "customers": 1, "near": ORIGIN})
    assert result.status_code == 404


def test_orders_require_positive_matching_prices_and_a_key(client):
    c = client
    a = seed(c, 0)
    payload = {"restaurant_id": a["restaurants"][0]["id"], "delivery": DROP,
               "items": [{"name": "Pasta", "quantity": 2, "price": 12500}]}
    h = auth(a["customers"][0])
    assert c.post("/api/orders", headers=h, json=payload).status_code == 422
    h["Idempotency-Key"] = "lunch"
    assert c.post("/api/orders", headers=h, json={**payload, "total": 1}).status_code == 422
    result = c.post("/api/orders", headers=h, json=payload)
    assert result.status_code == 201 and result.json()["total"] == 25000


def test_capacity_one_and_cancellation_race(client):
    c = client
    a = seed(c, 1, 1)
    rider = a["riders"][0]
    ping(c, rider)
    oid = ready(c, a)
    assert dispatch()
    first = offers(c, rider)[0]
    next_id = ready(c, a)
    assert dispatch() and offers(c, rider) == [first]
    with ThreadPoolExecutor(2) as pool:
        attempt = pool.submit(accept, c, rider, first)
        cancel = pool.submit(change, c, oid, a["restaurants"][0], "CANCELLED")
        assert cancel.result().status_code == 200
        assert attempt.result().status_code in (200, 409)
    assert accept(c, rider, first).status_code == 409
    run_sql("UPDATE dispatch_jobs SET due_at=now()")
    assert dispatch()
    assert [o["order_id"] for o in offers(c, rider)] == [next_id]


def test_signature_bound_to_exact_bytes():
    raw = b'{"id":1}'
    now = str(int(time.time()))
    secret = str(uuid4())
    mac = hmac.digest(secret.encode(), now.encode() + b"." + raw, "sha256").hex()
    header = f"t={now},v1={mac}"
    verify_signature(raw, header, secret)
    with pytest.raises(Problem):
        verify_signature(b'{"id": 1}', header, secret)
