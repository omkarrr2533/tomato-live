"""Run on an isolated deployment with evaluation enabled. Uses only public HTTP APIs."""
import argparse
import asyncio
import hmac
import json
import os
import random
import time
from collections import Counter
from uuid import uuid4

import httpx

CENTER = {"lat": 19.88, "lng": 75.32}


def headers(actor):
    return {"Authorization": "Bearer " + actor["token"]}


def nearby(rng):
    return {k: round(v + rng.uniform(-0.01, 0.01), 6) for k, v in CENTER.items()}


async def simulate(args):
    secret = os.environ["WEBHOOK_SECRET"].encode()
    started = time.monotonic()
    rng = random.Random(43)
    placed, assigned, delivered = set(), set(), set()
    peaks = Counter()
    payment_times, ready_times, latency = {}, {}, []
    done = asyncio.Event()
    positions = {}

    async with httpx.AsyncClient(base_url=args.url.rstrip("/") + "/", timeout=20,
                                limits=httpx.Limits(max_connections=40), trust_env=False) as client:
        async def call(method, path, **kwargs):
            res = await client.request(method, "api/" + path, **kwargs)
            res.raise_for_status()
            return res.json()

        actors = await call("POST", "eval/actors", json={
            "riders": args.riders, "customers": min(args.orders, 300), "restaurants": 8,
            "near": CENTER, "rider_capacity": 2,
        })
        riders = actors["riders"]
        for rider in riders:
            positions[rider["id"]] = nearby(rng)

        async def ping(rider):
            pos = positions[rider["id"]]
            for key in ("lat", "lng"):
                pos[key] += rng.uniform(-0.0004, 0.0004)
            await call("POST", f"riders/{rider['id']}/location", headers=headers(rider), json=pos)

        async def movement():
            while not done.is_set():
                try:
                    await asyncio.wait_for(done.wait(), 5)
                except TimeoutError:
                    await asyncio.gather(*(ping(r) for r in riders))

        async def change(oid, actor, status):
            return await call("POST", f"orders/{oid}/status", headers=headers(actor),
                              json={"status": status})

        gate = asyncio.Semaphore(18)

        async def place(i):
            await asyncio.sleep(args.spread * i / args.orders)
            async with gate:
                customer = actors["customers"][i % len(actors["customers"])]
                rest = actors["restaurants"][i % 8]
                body = {"restaurant_id": rest["id"], "delivery": nearby(rng),
                        "items": [{"name": "Pizza", "quantity": 1, "price": 15000}]}
                order = await call("POST", "orders", json=body,
                                   headers={**headers(customer), "Idempotency-Key": str(uuid4())})
                oid = order["id"]
                assert oid not in placed
                placed.add(oid)
                event = {"id": str(uuid4()), "type": "payment.succeeded",
                         "data": {"order_id": oid, "amount": order["total"]}}
                raw = json.dumps(event).encode()
                ts = str(int(time.time()))
                mac = hmac.digest(secret, ts.encode() + b"." + raw, "sha256").hex()
                await call("POST", "payments/webhook", content=raw, headers={
                    "Content-Type": "application/json", "X-Signature": f"t={ts},v1={mac}"})
                payment_times[oid] = time.monotonic()
                await change(oid, rest, "ACCEPTED")
                ready_times[oid] = time.monotonic()
                await change(oid, rest, "READY")

        async def serve(rider):
            rid = rider["id"]
            path = f"api/riders/{rid}/offers"
            auth = headers(rider)
            while not done.is_set():
                offers = (await call("GET", f"riders/{rid}/offers", headers=auth))["offers"]
                if len(offers) > rider["capacity"]:
                    raise AssertionError("Too many pending offers")
                carried = []
                for offer in offers:
                    oid = offer["order_id"]
                    if oid not in placed:
                        continue
                    # Make two competing accepts for every offer.
                    url = f"{path}/{offer['offer_id']}/accept"
                    replies = await asyncio.gather(*(client.post(url, headers=auth) for _ in range(2)))
                    codes = sorted(r.status_code for r in replies)
                    if codes != [200, 409] or oid in assigned:
                        raise AssertionError(f"Invalid assignment for {oid}: {codes}")
                    assigned.add(oid)
                    latency.append(time.monotonic() - ready_times[oid])
                    carried.append(oid)
                    peaks[rid] = max(peaks[rid], len(carried))
                    await change(oid, rider, "PICKED_UP")
                if carried:
                    await asyncio.sleep(1)
                    for oid in carried:
                        result = await change(oid, rider, "DELIVERED")
                        assert result["rider_id"] == rid and result["status"] == "DELIVERED"
                        delivered.add(oid)
                        if len(delivered) == args.orders:
                            done.set()
                await asyncio.sleep(1)

        await asyncio.gather(*(ping(r) for r in riders))
        tasks = [movement(), *(place(i) for i in range(args.orders)), *(serve(r) for r in riders)]
        try:
            async with asyncio.timeout(args.timeout):
                async with asyncio.TaskGroup() as group:
                    for task in tasks:
                        group.create_task(task)
        finally:
            print(json.dumps({
                "created": len(placed), "paid": len(payment_times), "assigned": len(assigned),
                "delivered": len(delivered), "riders": len(riders),
                "max_observed_load": max(peaks.values(), default=0),
                "elapsed_seconds": round(time.monotonic() - started, 2),
                "p95_ready_to_accept_seconds": round(sorted(latency)[int(0.95*len(latency))], 2)
                if latency else None,
            }, indent=2))
        assert placed == assigned == delivered and len(placed) == args.orders


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--spread", type=float, default=0, help="Order arrival window in seconds")
    parser.add_argument("--timeout", type=float, default=120)
    options = parser.parse_args()
    if options.orders < 1 or not 1 <= options.riders <= 500:
        parser.error("Use at least one order and 1 to 500 riders")
    asyncio.run(simulate(options))
