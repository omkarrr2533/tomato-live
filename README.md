# Tomato Live

Food delivery dispatch and live tracking in Python and PostgreSQL.

The schema uses one durable queue row per ready order and one reservable slot per unit of rider capacity. PostgreSQL enforces both uniqueness rules even when multiple workers run. Rider locations use a GiST spatial index over earth coordinates.

Implementation in progress. See [the schema](app/schema.sql) for the data model.
