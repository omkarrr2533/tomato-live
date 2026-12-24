# Tomato Live

A Python delivery API for taking paid orders, offering them to nearby riders, and streaming progress to customers. FastAPI serves HTTP and SSE. PostgreSQL stores orders, schedules dispatch and indexes rider coordinates.

[Backend modules](app) · [Integration tests](tests) · [Simulator](simulate.py) · [CI runs](https://github.com/omkarrr2533/tomato-live/actions)

[Open the live app](https://tomato-live-8g9u.onrender.com/) · [API reference](https://tomato-live-8g9u.onrender.com/docs) · [Health](https://tomato-live-8g9u.onrender.com/health)

## Track a delivery with two phones

1. On the customer phone, choose **Drop-off** and **Use my location**. Check the accuracy. Select pickup on the street map or enter its latitude and longitude. You can also enter both points manually. The blue dot stays local to your browser. Only the selected stops become part of the order.
2. Enter the package and value, then create the delivery. This is a pickup you arrange yourself. The app acknowledges a ready package and uses the challenge's signed mock payment. It doesn't purchase food, take money or contact a restaurant.
3. Send the single-use rider link privately to a trusted person near pickup. The link grants the rider role to the first person who redeems it. Keep both tabs open. Sessions use per-tab storage and expire after 24 hours. Closing a tab can lose access.
4. The rider opens the link on a phone, joins, allows GPS and accepts the offer within 30 seconds. Stay within 5 km of pickup (default). If the offer expires, wait for dispatch to retry. Only the assigned rider sees the drop-off. Keep the page in the foreground and use the controls only while safely stopped.
5. Confirm pickup and delivery on the rider phone. The customer sees GPS updates, order status and estimated arrival. A rider can pause sharing. A stale fix disappears after 60 seconds. Closing a tab or suspending the browser can interrupt updates. Use HTTPS or localhost.

The private fleet uses the same PostgreSQL dispatch queue, offers, capacity slots and authenticated SSE as the public contract. The invitation UUID travels in a URL fragment, is redeemed via POST and is stored as a digest on the server. Real device locations never enter the simulator or public evaluation fleet. Current rider coordinates are overwritten on each fix and removed at completion. A periodic cleanup removes expired private trips and associated records in batches.

The map uses [Leaflet](https://leafletjs.com/) and [OpenStreetMap](https://www.openstreetmap.org/copyright). OSRM selects the quickest returned driving route, going through pickup until collection. It excludes current traffic. Route requests use stored coordinates and run outside database transactions. A bounded cache and one-request-per-second budget protect the shared routing service. The app labels a distance-based estimate if routing fails. [FOSSGIS](https://routing.openstreetmap.de/about.html) processes and logs route coordinates, and the browser fetches map tiles from OpenStreetMap. Use non-sensitive stops on this evaluation instance. For a larger deployment, set `OSRM_URL` to a dedicated driving router base URL, provide a dedicated tile service, restrict account creation and configure abuse protection.

## Optional simulator

Start Compose and open [the simulator](http://127.0.0.1:8000/demo). The app opens a private sample delivery. See the rider move, check the ETA, expand the receipt and ask support about the order. Use **New order** to choose an item and destination. You can cancel while the kitchen is preparing your order, or watch the dispatch worker assign it and click **Finish delivery** after pickup. **My orders** restores previous journeys in the current browser session.

[Desktop simulation](docs/desktop.png) · [Mobile simulation](docs/mobile.png)

The map is an illustrated Pune route. Addresses, rider names, motion and payments are simulated. The dashboard reads real PostgreSQL records through the order, tracking and support APIs. The browser holds a 24-hour demo customer token in session storage. It never receives a provider secret or another role's token.

- Compose enables the demo by default. For a native or hosted instance, set `ENABLE_DEMO=true`. The evaluation hook remains independent.
- A demo uses a separate restaurant and rider fleet per delivery. Normal dispatch and evaluation cannot claim these riders. A demo checkout signs a fixed-menu mock payment on the server and advances through the same payment and order functions.
- While a tab is open it requests a simulation step every five seconds. The route uses elapsed time. Reopening the tab can advance the rider to the current step. Tracking streams receive committed snapshots.
- This public demo creates persistent test data. Enable it only on a disposable or controlled evaluation instance. Limit requests at the hosting edge and turn off both demo and evaluation after judging.

## Run locally

Use Docker Compose with a new database. Copy `.env.example` to `.env`, generate separate secrets for each blank value and set `ENABLE_EVAL=true` for a test run. Use hex for the database password so it is safe inside the connection URL.

```sh
python -c "import secrets; print(secrets.token_hex(32))"
docker compose up --build -d
docker compose exec api python simulate.py --orders 10 --riders 5
```

Open [Swagger](http://127.0.0.1:8000/docs). The [health check](http://127.0.0.1:8000/health) checks database connectivity. The OpenAPI schema is at `/openapi.json`.

For a native install, use Python 3.13 and a dedicated PostgreSQL database with `cube` and `earthdistance` available. Set the environment variables in the shell. Native startup reads the process environment directly.

```sh
python -m pip install -r requirements-dev.txt
python -m uvicorn app.main:app --port 8000
```

## Configuration and deployment

Build the Dockerfile, attach a persistent PostgreSQL database and expose the container over HTTPS. The service listens on `PORT` (default 8000). Use a direct or session-pooled database connection so LISTEN stays on one session. Give only trusted roles create privileges in the database schema. Startup installs [the schema](app/schema.sql) under an advisory lock. Use a separate database for each environment.

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | PostgreSQL connection URI. Compose makes this from `POSTGRES_PASSWORD`. |
| `JWT_SECRET` | Private random signing key of at least 32 characters. Keep it separate from the mock payment secret. |
| `WEBHOOK_SECRET` | Provider signing key. Use the organizer's test value only on an isolated evaluation deployment. |
| `ENABLE_EVAL` | Defaults to false. Enable only for testing. The public hook can create test identities. |
| `DISPATCH_RADIUS_M` | Search radius from the restaurant, 5000 metres by default. |
| `DISPATCH_WORKERS` | Two background threads by default. Zero pauses the queue for testing. |
| `SUPPORT_PER_MINUTE` | Support calls allowed per account per minute, default 30. |

Use one web process initially. Each process uses up to 16 pooled database connections plus one listener. Keep the service awake during evaluation, disable proxy buffering on the SSE endpoint, and verify the public health check, docs and simulator before sharing the URL.

## Try an order

1. Call `POST /api/eval/actors` with the body below. Keep the returned tokens private. They last 24 hours. Use **Authorize** in Swagger to switch identities or send `Authorization: Bearer <token>`.

```json
{"riders":2,"restaurants":1,"customers":1,"near":{"lat":19.88,"lng":75.32},"rider_capacity":2}
```

2. Have each rider POST `{"lat":19.881,"lng":75.321}` to `/api/riders/{id}/location` every five seconds. A rider becomes available after the first ping.
3. As the customer, POST to `/api/orders` with `Idempotency-Key: lunch-1`. Substitute the restaurant UUID in this example.

```json
{
  "restaurant_id": "00000000-0000-0000-0000-000000000001",
  "delivery": {"lat": 19.89, "lng": 75.33},
  "items": [{"name": "Pizza", "quantity": 2, "price": 15000}]
}
```

All prices are integer minor units. The sample totals 30000. A mock client can also supply a positive `total` alone. With both fields, the total must match the items. There is no external menu or pricing service. A new order returns 201. Replaying the same normalized request for the same customer returns the current order with 200. Changing it under the same key returns 409.

4. The mock provider calls `POST /api/payments/webhook`. This Python example uses the same signing convention as [the simulator](simulate.py).

```python
import hmac, json, os, time, uuid
import httpx

order = {"id": "<order UUID>", "total": 30000}
event = {"id": str(uuid.uuid4()), "type": "payment.succeeded",
         "data": {"order_id": order["id"], "amount": order["total"]}}
raw = json.dumps(event).encode()
t = str(int(time.time()))
sig = hmac.digest(os.environ["WEBHOOK_SECRET"].encode(), t.encode() + b"." + raw, "sha256").hex()
r = httpx.post("http://127.0.0.1:8000/api/payments/webhook", content=raw,
               headers={"Content-Type": "application/json", "X-Signature": f"t={t},v1={sig}"})
r.raise_for_status()
```

The server checks the original bytes, a five-minute timestamp window and the exact order total. The event ID and order ID are both unique in the payment ledger. Replays return 409 without applying a second payment. Payment sets `paid=true`. The restaurant still needs to accept.

5. Use `POST /api/orders/{id}/status` with `{"status":"ACCEPTED"}`, then `{"status":"READY"}`, as the restaurant. A worker creates the offer after commit.
6. As the selected rider, GET `/api/riders/{id}/offers` and POST `/api/riders/{id}/offers/{offerId}/accept` with no body. Use the returned `offer_id`. Acceptance binds the rider while the food stays READY.
7. The assigned rider posts PICKED_UP, then DELIVERED to the status endpoint. Fetch the order at `GET /api/orders/{id}`. The customer, restaurant, assigned rider and admin can read it.

A customer can cancel a PLACED or ACCEPTED order. The restaurant or admin can also cancel a READY order. Post CANCELLED to cancel. Pickup closes the cancellation window. Terminal states release the slot. Refunds are outside this mock provider's scope. Admins can oversee transitions and read ops data. Provision an admin only from a trusted shell with `python -m app.actors admin`. The same CLI supports customers, restaurants and riders when evaluation is disabled.

Errors have one shape, for example `{"error":{"code":"unpaid","message":"Payment must succeed first"}}`. Expect 401 for invalid credentials, 403 for an actor mismatch, 404 for missing resources, 409 for state conflicts, 422 for invalid input and 429 for support throttling.

## Live tracking and support

```sh
curl -N -H "Authorization: Bearer $CUSTOMER_TOKEN" "$BASE_URL/api/orders/$ORDER_ID/track"
```

The customer or admin receives a named `tracking` SSE event with a complete order snapshot. Committed location or state changes trigger another snapshot. Each process has one LISTEN connection. Subscribers wait in memory without holding database connections. Snapshots coalesce rapid updates, refresh every ten seconds and stop at terminal states or token expiry. Reconnect to receive the current state. There is no historical event replay.

ETA uses straight-line distance with a 1.25 detour factor at 5.5 m/s. Before pickup it accounts for the trip to the restaurant, the delivery leg and an estimated preparation or handoff allowance. After pickup it uses the remaining distance. The API hides stale positions and returns a null ETA for offline assigned riders. It does not query live traffic.

POST `{"order_id":"<UUID>","question":"Where is my order?"}` or `{"order_id":"<UUID>","question":"Why is it late?"}` to `/api/support/ask`. A small local naive Bayes model chooses between two Python tools. Each tool checks order ownership and reads the database. The API returns the chosen tool, the order snapshot and a templated answer. It never takes status, account or delivery facts from the question. The classifier handles a narrow set of English intents. No external model or API key is required.

Admins can GET `/api/ops/orders/{id}/delay` to see the current stage, time in that stage and a reason code such as AWAITING_RIDER or STALE_LOCATION. These are observed bottlenecks. Without a promised arrival time, there is no reliable way to claim a missed deadline or blame traffic.

## How dispatch stays consistent

- **Queue reliability.** READY and the dispatch job commit together. Workers poll due jobs and lock the order with `FOR UPDATE SKIP LOCKED`. A crash rolls back the reservation and leaves the job available.
- **Distance and freshness.** One location row per rider is updated in place. A GiST index narrows the search to a bounding box. An exact spherical distance filter removes its corners. The worker computes the candidate positions once per rider and uses chord distance to rank the matches. Chord and arc distance increase together on a sphere within the delivery radius. The server excludes pings at least 60 seconds old. This avoids one scheduled offline timer per rider.
- **Parallel workers.** A rider has one slot row per unit of capacity. Pending offers reserve slots. Partial unique indexes allow only one active claim for each order and each slot. If another transaction wins after the candidate read, the insert does nothing and the job stays due.
- **Expiry.** The worker schedules its next check at the 30-second deadline. The acceptance request locks the order and checks the wall clock again. A late request fails even if the worker has stopped. The worker expires the old claim and tries the next rider. It retries after one second when no candidate exists and skips recently expired riders for 60 seconds.
- **Capacity release.** Acceptance, cancellation, expiry and delivery all lock the order first. Delivery or cancellation closes the claim in the same transaction, making the slot reusable.

## Routing and operations

- `GET /api/orders/{id}/events` returns the timestamped status history for authorized order participants. Existing orders created before this feature will only have events for later transitions.
- `GET /api/riders/{id}/route` groups up to two assigned orders from the same restaurant when drop-offs are within 1 km. It combines pickup and orders the drops by straight-line distance from the kitchen. When riders are equally close, dispatch favors a compatible second delivery. A rider must still accept each offer. Pickup and delivery immediately update the stop list.
- `GET /api/ops/dispatch` provides admin-only queue depth, due jobs, oldest waiting order age and fresh rider count. It excludes interactive demo traffic.

## Verification

Set `TEST_DATABASE_URL` to a separate PostgreSQL database whose name ends in `_test`. Tests create a disposable schema, run Uvicorn on a random port and exercise the real HTTP handlers. They change stored deadlines to test expiry without sleeping for a minute.

```sh
python -m pytest -q
# With the demo running, Chrome installed and the Playwright package available
python tests/browser_check.py
python simulate.py --orders 200 --riders 100
python simulate.py --orders 300 --riders 100 --timeout 120
```

Use a fresh isolated service with evaluation enabled and the same webhook secret as the simulator. Pass `--url` for a deployed instance. The simulator creates real test rows, moves riders every five seconds and races two accepts per offer. It fails if both succeed, if delivery ownership changes, if pending offers exceed capacity or if the timeout expires. It reports observed load and the 95th percentile from the READY request to accepted response, including polling and network time. These synthetic journeys do not simulate real driving times.


## AI usage log

- 2026-12-24: ChatGPT (Skydive) reviewed the repository, live app and CI results, and drafted ARCHITECTURE.md. It tested a synthetic delivery, the evaluator actor endpoint and incognito page loading. Outdoor GPS and every endpoint were not manually verified.
- - This entry covers the submission-readiness review only; earlier AI-assisted development should be recorded separately.
