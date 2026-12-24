import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from . import demo, dispatch, live, orders, support
from .actors import provision
from .config import Settings
from .db import Database
from .models import NewOrder, OrderView, Point, Question, Seed, Transition, Webhook
from .security import Problem, User, require, verify_signature
from .tracking import Gateway, lookup, view


async def expire_trips(db):
    while True:
        try:
            await run_in_threadpool(live.purge, db)
        except Exception:
            logging.exception("Could not expire private trips")
        await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(app):
    settings = getattr(app.state, "settings", None) or Settings.load()
    app.state.settings = settings
    db = app.state.db = Database(settings.dsn)
    await run_in_threadpool(db.initialize)
    gateway = app.state.gateway = Gateway(db)
    workers = dispatch.Workers(db, settings)
    workers.start()
    expiry = asyncio.create_task(expire_trips(db))
    try:
        yield
    finally:
        expiry.cancel()
        await asyncio.gather(expiry, return_exceptions=True)
        await run_in_threadpool(workers.close)
        await run_in_threadpool(gateway.close)
        db.pool.dispose()


app = FastAPI(title="Tomato Live", version="1.0.0", lifespan=lifespan,
              description="Amounts use integer minor units. Authenticate with a bearer JWT.")


web = Path(__file__).with_name("web")
app.include_router(demo.router)
app.include_router(live.router)
app.mount("/assets", StaticFiles(directory=web), name="assets")


@app.get("/", include_in_schema=False)
@app.get("/rider", include_in_schema=False)
def home():
    return FileResponse(web / "live.html", headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'self'; script-src 'self' https://unpkg.com; "
                                   "style-src 'self' https://unpkg.com 'unsafe-inline'; "
                                   "img-src 'self' data: https://tile.openstreetmap.org; "
                                   "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
                                   "form-action 'self'",
        "Permissions-Policy": "geolocation=(self)",
        "Referrer-Policy": "strict-origin",
    })


@app.get("/demo", include_in_schema=False)
def simulation():
    return FileResponse(web / "index.html", headers={
        "Cache-Control": "no-cache",
        "Content-Security-Policy": "default-src 'self'; object-src 'none'; "
                                   "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        "Referrer-Policy": "no-referrer",
    })


def error(status, code, message):
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


@app.exception_handler(Problem)
async def domain_error(request, exc):
    return error(exc.status, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    issue = exc.errors()[0]
    return error(422, "invalid_input", ".".join(map(str, issue["loc"])) + ": " + issue["msg"])


@app.exception_handler(HTTPException)
async def http_error(request, exc):
    return error(exc.status_code, "http_error", str(exc.detail))


@app.exception_handler(Exception)
async def unexpected(request, exc):
    logging.exception("Request failed", exc_info=exc)
    return error(500, "internal_error", "Unexpected server error")


@app.get("/health")
def health(request: Request):
    with request.app.state.db.transaction() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/api/eval/actors", tags=["Evaluation"])
def actors(body: Seed, request: Request):
    settings = request.app.state.settings
    require(settings.evaluation, 404, "disabled", "Evaluation hook is disabled")
    with request.app.state.db.transaction() as conn:
        return {
            "customers": provision(conn, settings, "customer", body.customers, body.near),
            "restaurants": provision(conn, settings, "restaurant", body.restaurants, body.near),
            "riders": provision(conn, settings, "rider", body.riders, body.near, body.rider_capacity),
        }


@app.post("/api/orders", tags=["Orders"], response_model=OrderView, status_code=201,
          responses={200: {"model": OrderView, "description": "Idempotent replay"}})
def place(body: NewOrder, user: User, request: Request, response: Response,
          key: Annotated[str, Header(alias="Idempotency-Key", min_length=1,
                                     max_length=128, pattern=r"^\S+$")]):
    with request.app.state.db.transaction() as conn:
        oid, created = orders.create_order(conn, user, body, key)
        if not created:
            response.status_code = 200
        return view(lookup(conn, oid, user))


@app.get("/api/orders/{id}", tags=["Orders"], response_model=OrderView)
def get_order(id: UUID, user: User, request: Request):
    with request.app.state.db.transaction() as conn:
        return view(lookup(conn, id, user))


@app.post("/api/orders/{id}/status", tags=["Orders"], response_model=OrderView)
def change(id: UUID, body: Transition, user: User, request: Request):
    with request.app.state.db.transaction() as conn:
        orders.transition(conn, user, id, body.status)
        return view(lookup(conn, id, user))


@app.post("/api/payments/webhook", tags=["Payments"])
async def webhook(body: Webhook, request: Request,
                  signature: Annotated[str, Header(alias="X-Signature")] = ""):
    verify_signature(await request.body(), signature, request.app.state.settings.webhook_secret)

    def apply():
        with request.app.state.db.transaction() as conn:
            orders.record_payment(conn, body)

    await run_in_threadpool(apply)
    return {"received": True}


@app.post("/api/riders/{id}/location", tags=["Riders"])
def location(id: UUID, body: Point, user: User, request: Request):
    user.check("rider", id)
    require(user.role == "rider", 403, "rider_only", "Use the rider token")
    with request.app.state.db.transaction() as conn:
        live.check_ping(conn, id)
        dispatch.ping(conn, id, body)
    return {"online": True}


@app.get("/api/riders/{id}/offers", tags=["Riders"])
def offers(id: UUID, user: User, request: Request):
    user.check("rider", id)
    with request.app.state.db.transaction() as conn:
        return {"offers": dispatch.pending(conn, id)}


@app.post("/api/riders/{id}/offers/{offerId}/accept", tags=["Riders"], response_model=OrderView)
def take(id: UUID, offerId: UUID, user: User, request: Request):
    user.check("rider", id)
    require(user.role == "rider", 403, "rider_only", "Use the rider token")
    with request.app.state.db.transaction() as conn:
        oid = dispatch.accept(conn, id, offerId)
        return view(lookup(conn, oid, user))


@app.get("/api/orders/{id}/track", tags=["Tracking"], response_class=StreamingResponse,
         responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
def track(id: UUID, user: User, request: Request):
    """Stream tracking events with the order, rider_location and eta_seconds."""
    gateway = request.app.state.gateway
    gateway.snapshot(id, user)  # Reject unauthorized subscriptions before sending headers.
    return StreamingResponse(gateway.stream(id, user), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/support/ask", tags=["Support"])
def ask(body: Question, user: User, request: Request):
    with request.app.state.db.transaction() as conn:
        return support.ask(conn, user, body, request.app.state.settings.support_per_minute)


@app.get("/api/ops/orders/{id}/delay", tags=["Support"])
def delay(id: UUID, user: User, request: Request):
    user.check("admin")
    with request.app.state.db.transaction() as conn:
        row = lookup(conn, id, user)
        code, detail = support.reason(row)
        return {"order_id": id, "status": row["status"], "stage_seconds": row["stage_seconds"],
                "delay_reason": code, "detail": detail}


@app.get("/api/orders/{id}/events", tags=["Orders"])
def events(id: UUID, user: User, request: Request):
    """Persisted transition history, scoped to the same participants as GET /orders/{id}."""
    with request.app.state.db.transaction() as conn:
        lookup(conn, id, user)
        rows = conn.execute("""
            SELECT status,occurred_at FROM order_events WHERE order_id=%s ORDER BY occurred_at
        """, (id,)).fetchall()
        return {"events": rows}


@app.get("/api/riders/{id}/route", tags=["Riders"])
def route(id: UUID, user: User, request: Request):
    """Return the current pickup and ordered delivery stops for this rider."""
    user.check("rider", id)
    with request.app.state.db.transaction() as conn:
        return dispatch.route(conn, id)


@app.get("/api/ops/dispatch", tags=["Support"])
def queue_metrics(user: User, request: Request):
    user.check("admin")
    with request.app.state.db.transaction() as conn:
        return conn.execute("""
            SELECT count(*) AS queued,
              count(*) FILTER (WHERE j.due_at<=now()) AS due,
              coalesce(max(extract(epoch FROM now()-o.status_at))::int,0) AS oldest_seconds,
              (SELECT count(*) FROM locations l JOIN actors r ON r.id=l.rider_id
               WHERE r.fleet IS NULL AND l.seen_at>now()-interval '60 seconds') AS online_riders
            FROM dispatch_jobs j JOIN orders o ON o.id=j.order_id
            JOIN actors a ON a.id=o.restaurant_id WHERE a.fleet IS NULL
        """).fetchone()
