from dataclasses import replace
from uuid import uuid4

from app.main import app
from test_api import accept, auth, change, dispatch, offers, ping, ready, run_sql, seed


def new_guest(client):
    response = client.post("/api/demo/session")
    assert response.status_code == 200, response.text
    data = response.json()
    return data["order_id"], auth(data)


def test_isolated_guest_journey(client):
    oid, h = new_guest(client)
    other, stranger = new_guest(client)
    real = seed(client, 1)["riders"][0]
    ping(client, real, 18.548, 73.889)
    assert dispatch() and dispatch()
    assert not offers(client, real)
    assert client.post("/api/demo/tick", headers=h).status_code == 200
    state = client.get(f"/api/orders/{oid}", headers=h).json()
    assert state["status"] == "PICKED_UP" and state["rider_location"] and state["paid"]
    assert client.get(f"/api/orders/{other}/events", headers=h).status_code == 403
    url = f"/api/demo/orders/{oid}/finish"
    assert client.post(url, headers=stranger).status_code == 409
    assert client.post(url, headers=h).status_code == 200
    history = client.get("/api/demo/orders", headers=h).json()
    assert len(history["orders"]) == 1 and history["orders"][0]["status"] == "DELIVERED"
    events = client.get(f"/api/orders/{oid}/events", headers=h).json()["events"]
    assert [e["status"] for e in events] == ["PLACED","ACCEPTED","READY","PICKED_UP","DELIVERED"]
    assert client.post("/api/demo/tick", headers=auth(real)).status_code == 403


def test_checkout_retry_and_cancel(client):
    initial, h = new_guest(client)
    h["Idempotency-Key"] = str(uuid4())
    payload = {"item": "Lime soda", "quantity": 2, "destination": "office"}
    def place():
        return client.post("/api/demo/orders", json=payload, headers=h)
    oid = place().json()["order_id"]
    assert oid != initial and place().json()["order_id"] == oid
    payload["quantity"] = 4
    assert place().status_code == 409
    result = client.get(f"/api/orders/{oid}", headers=h).json()
    assert result["total"] == 17800 and result["status"] == "ACCEPTED"
    cancel = client.post(f"/api/orders/{oid}/status", headers=h, json={"status": "CANCELLED"})
    assert cancel.json()["status"] == "CANCELLED"


def test_opt_out_and_web_assets(client, monkeypatch):
    for path in ["/", "/assets/style.css", "/assets/app.js", "/assets/map.svg"]:
        assert client.get(path).status_code == 200
    assert client.get("/assets/config.py").status_code == 404
    monkeypatch.setattr(app.state, "settings", replace(app.state.settings, demo=False))
    assert client.post("/api/demo/session").status_code == 404


def test_route_batching_and_pickup_progress(client):
    a = seed(client, 1, 2)
    rider = a["riders"][0]
    ping(client, rider)
    ids = [ready(client, a), ready(client, a)]
    run_sql("UPDATE orders SET drop_lat=19.888 WHERE id=%s", ids[1])
    assert dispatch() and dispatch()
    for offer in offers(client, rider):
        assert accept(client, rider, offer).status_code == 200
    path = f"/api/riders/{rider['id']}/route"
    def route():
        return client.get(path, headers=auth(rider)).json()["routes"]
    assert client.get(path, headers=auth(a["customers"][0])).status_code == 403
    assert client.get("/api/ops/dispatch", headers=auth(rider)).status_code == 403
    assert len(route()) == 1 and route()[0]["batched"]
    stops = route()[0]["stops"]
    assert [s["kind"] for s in stops] == ["pickup", "delivery", "delivery"]
    assert stops[1]["order_id"] == ids[1]
    for oid in ids:
        assert change(client, oid, rider, "PICKED_UP").status_code == 200
    assert len(route()[0]["stops"]) == 2
    assert change(client, ids[1], rider, "DELIVERED").status_code == 200
    assert not route()[0]["batched"]
