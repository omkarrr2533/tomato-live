-- Install into a dedicated database. Only the app owner may create objects here.
CREATE EXTENSION IF NOT EXISTS cube;
CREATE EXTENSION IF NOT EXISTS earthdistance;

CREATE TABLE IF NOT EXISTS actors (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    role text NOT NULL CHECK (role IN ('customer','restaurant','rider','admin')),
    lat double precision CHECK (lat BETWEEN -90 AND 90),
    lng double precision CHECK (lng BETWEEN -180 AND 180),
    capacity smallint CHECK (capacity BETWEEN 1 AND 10),
    CHECK ((role = 'rider') = (capacity IS NOT NULL)),
    CHECK (role <> 'restaurant' OR (lat IS NOT NULL AND lng IS NOT NULL))
);

-- NULL is the normal fleet. Each interactive demo has its own private riders.
ALTER TABLE actors ADD COLUMN IF NOT EXISTS fleet uuid;
CREATE INDEX IF NOT EXISTS private_fleet ON actors (fleet) WHERE fleet IS NOT NULL;

-- A ping overwrites one small row. No order history or user profile is rewritten.
CREATE TABLE IF NOT EXISTS locations (
    rider_id uuid PRIMARY KEY REFERENCES actors,
    lat double precision NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lng double precision NOT NULL CHECK (lng BETWEEN -180 AND 180),
    seen_at timestamptz NOT NULL DEFAULT clock_timestamp()
) WITH (fillfactor=80);
CREATE INDEX IF NOT EXISTS nearby ON locations USING gist (ll_to_earth(lat,lng));

CREATE TABLE IF NOT EXISTS orders (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id uuid NOT NULL REFERENCES actors,
    restaurant_id uuid NOT NULL REFERENCES actors,
    rider_id uuid REFERENCES actors,
    drop_lat double precision NOT NULL,
    drop_lng double precision NOT NULL,
    total bigint NOT NULL CHECK (total > 0),
    items jsonb NOT NULL,
    status text NOT NULL DEFAULT 'PLACED'
        CHECK (status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')),
    paid_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    request_key text NOT NULL,
    request_hash text NOT NULL,
    UNIQUE(customer_id, request_key),
    CHECK (status IN ('PLACED','CANCELLED') OR paid_at IS NOT NULL),
    CHECK (status NOT IN ('PICKED_UP','DELIVERED') OR rider_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS rider_active ON orders (rider_id)
    WHERE status IN ('READY','PICKED_UP');
CREATE INDEX IF NOT EXISTS customer_history ON orders(customer_id, created_at DESC);

CREATE TABLE IF NOT EXISTS order_events (
    order_id uuid REFERENCES orders ON DELETE CASCADE,
    status text NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (order_id, status)
);

CREATE TABLE IF NOT EXISTS demo_orders (
    order_id uuid PRIMARY KEY REFERENCES orders ON DELETE CASCADE,
    rider_id uuid NOT NULL REFERENCES actors,
    destination text NOT NULL,
    sample boolean NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    event_id text PRIMARY KEY,
    order_id uuid UNIQUE NOT NULL REFERENCES orders,
    amount bigint NOT NULL CHECK (amount > 0),
    received_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- The READY transition inserts this job in the very same transaction.
CREATE TABLE IF NOT EXISTS dispatch_jobs (
    order_id uuid PRIMARY KEY REFERENCES orders,
    due_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS jobs_due ON dispatch_jobs (due_at);

-- Provision exactly capacity slots per rider. A pending offer holds a slot.
CREATE TABLE IF NOT EXISTS rider_slots (
    rider_id uuid REFERENCES actors,
    slot smallint CHECK (slot > 0),
    PRIMARY KEY (rider_id, slot)
);
CREATE TABLE IF NOT EXISTS offers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id uuid NOT NULL REFERENCES orders,
    rider_id uuid NOT NULL,
    slot smallint NOT NULL,
    state text NOT NULL DEFAULT 'PENDING'
        CHECK (state IN ('PENDING','ACCEPTED','EXPIRED','CANCELLED','COMPLETED')),
    expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '30 seconds',
    FOREIGN KEY (rider_id,slot) REFERENCES rider_slots
);
CREATE UNIQUE INDEX IF NOT EXISTS one_claim_per_order ON offers(order_id)
    WHERE state IN ('PENDING','ACCEPTED');
CREATE UNIQUE INDEX IF NOT EXISTS one_claim_per_slot ON offers(rider_id,slot)
    WHERE state IN ('PENDING','ACCEPTED');
CREATE INDEX IF NOT EXISTS offer_attempts ON offers(order_id,rider_id,expires_at DESC);

CREATE TABLE IF NOT EXISTS rate_buckets (
    actor_id uuid PRIMARY KEY REFERENCES actors,
    minute timestamptz NOT NULL,
    calls integer NOT NULL
);

-- One customer and one isolated dispatch fleet per private trip.
CREATE TABLE IF NOT EXISTS live_trips (
    customer_id uuid PRIMARY KEY REFERENCES actors,
    order_id uuid UNIQUE REFERENCES orders ON DELETE CASCADE,
    invite_hash bytea UNIQUE,
    rider_id uuid UNIQUE REFERENCES actors,
    expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '24 hours'
);
CREATE INDEX IF NOT EXISTS live_expiry ON live_trips(expires_at);
