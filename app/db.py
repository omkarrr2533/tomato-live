from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from sqlalchemy.pool import QueuePool


class Database:
    def __init__(self, dsn):
        self.dsn = dsn
        self.pool = QueuePool(
            lambda: psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5),
            pool_size=12, max_overflow=8, timeout=5, recycle=300,
        )

    @contextmanager
    def transaction(self):
        lease = self.pool.connect()
        try:
            conn = lease.driver_connection
            with conn.transaction():
                yield conn
        except (psycopg.OperationalError, psycopg.InterfaceError):
            lease.invalidate()
            raise
        finally:
            lease.close()

    def initialize(self):
        with self.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(843235)")
            conn.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))


def notify(conn, order_id):
    # NOTIFY is visible to the SSE gateways only if the transaction commits.
    conn.execute("SELECT pg_notify('tomato', %s)", (str(order_id),))
