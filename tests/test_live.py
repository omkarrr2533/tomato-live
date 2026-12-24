from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx

from app import live, roads
from app.main import app
from test_api import ORIGIN, DROP, accept, auth, change, dispatch, offers, ping, run_sql, seed


def create(c):
    customer = c.post("/api/live/session").json()
    body = dict(invite=str(uuid4()), pickup=ORIGIN, delivery=DROP, item="Pizza", amount=18900)
    h = {**auth(customer), "Idempotency-Key": str(uuid4())}
    placed = c.post("/api/live/orders", headers=h, json=body)
    assert placed.status_code == 200, placed.text
    assert c.post("/api/live/orders", headers=h, json=body).json() == placed.json()
    assert c.post("/api/live/orders", headers=h, json={**body, "amount": 42}).status_code == 409
    return customer, placed.json()["order_id"], {"invite": body["invite"]}


def test_device_handoff(client, monkeypatch):
    c = client
    customer, oid, invitation = create(c)
    other = seed(c, 1)["riders"][0]
    ping(c, other)
    assert not dispatch()
    with ThreadPoolExecutor(2) as pool:
        tries = list(pool.map(lambda _: c.post("/api/live/join", json=invitation), range(2)))
    assert sorted(r.status_code for r in tries) == [200, 410]
    rider = next(r.json() for r in tries if r.status_code == 200)
    assert "delivery" not in c.get("/api/live/state", headers=auth(rider)).json()
    assert c.get("/api/live/route", headers=auth(rider)).status_code == 403
    ping(c, rider)
    assert dispatch() and not offers(c, other)
    assert accept(c, rider, offers(c, rider)[0]).status_code == 200
    assert change(c, oid, rider, "PICKED_UP").is_success
    assert c.post("/api/live/cancel", headers=auth(customer)).status_code == 409
    def router(url, **kwargs):
        assert "75.32000,19.88000;75.33000,19.89000" in url
        paths = [{"duration": t, "distance": 1850, "geometry": {"coordinates":
                  [[75.32, 19.88], [75.33, 19.89]]}} for t in (402, 315)]
        return httpx.Response(200, request=httpx.Request("GET", url),
                              json={"routes": paths, "waypoints": [{"distance": 9}]})
    monkeypatch.setattr(roads.httpx, "get", router)
    result = c.get("/api/live/route", headers=auth(customer))
    assert result.json()["eta_seconds"] == 315
    state = lambda: c.get("/api/live/state", headers=auth(customer)).json()
    assert state()["eta_seconds"] == 315 and state()["rider_location"] == ORIGIN
    assert c.delete("/api/live/location", headers=auth(rider)).is_success
    assert state()["rider_location"] is None and state()["eta_seconds"] is None
    ping(c, rider, **DROP)
    assert change(c, oid, rider, "DELIVERED").is_success
    assert c.post(f"/api/riders/{rider['id']}/location", headers=auth(rider), json=DROP).status_code == 410
    assert state()["status"] == "DELIVERED" and state()["rider_location"] is None
    c.post("/api/live/session")
    create(c)
    run_sql("UPDATE live_trips SET expires_at=now()-interval '1 second'")
    live.purge(app.state.db)
    assert c.get("/api/live/state", headers=auth(customer)).status_code == 404


def test_private_cancel(client):
    customer, oid, invitation = create(client)
    assert client.post("/api/live/cancel", headers=auth(customer)).is_success
    assert client.post("/api/live/join", json=invitation).status_code == 410
    assert client.get(f"/api/orders/{oid}", headers=auth(customer)).json()["status"] == "CANCELLED"
    assert client.get("/api/live/state").status_code == 401
