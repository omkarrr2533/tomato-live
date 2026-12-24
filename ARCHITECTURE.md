# Tomato Live architecture

## System
```
Customer and rider browsers -> FastAPI HTTP API -> PostgreSQL
Customer browser <- authenticated SSE <- FastAPI <- PostgreSQL notifications
PostgreSQL dispatch jobs <-> background workers -> offers and rider slots
```

FastAPI serves the web client, API and OpenAPI docs. PostgreSQL stores orders and locations, schedules dispatch and indexes rider coordinates. The separate simulator uses simulated movement; the two-phone flow uses permission-based GPS and a single-use rider invitation. Payments are mocked and signed, not real charges.

## Data model and flow
Accounts have customer, restaurant, rider or admin roles. Orders carry a customer, restaurant, destination, total and status. Payments, events, dispatch jobs and offers relate to orders. Each rider has a current location and capacity slots.
A READY order and its dispatch job commit together. Workers search fresh nearby riders and reserve a slot for an offer. The rider accepts before expiry, then marks pickup and delivery. Authenticated customers receive current order and rider state over SSE.

## Concurrency and failure
Workers lock due jobs and orders with FOR UPDATE SKIP LOCKED. Partial unique indexes enforce one active claim per order and slot. Offers reserve capacity and expire after 30 seconds; acceptance locks the order and checks the deadline again.
Delivery or cancellation releases the claim in the same transaction. A crashed transaction rolls back, leaving the job available. Locations at least 60 seconds old are excluded.

## Trade-offs
PostgreSQL is both store and queue, reducing moving parts but coupling dispatch throughput to the database. API ETA uses straight-line distance, a detour factor and assumed speed, not live traffic. The map uses OSRM road routes where available and a distance estimate otherwise; public routing and map services receive coordinates.
Support uses a narrow local classifier and database-backed tools rather than an external model; it does not infer order facts from the question. See README.md for setup, evaluator endpoints, verification and operations.
