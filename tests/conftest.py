"""The test suite creates a throwaway schema in a dedicated *_test database."""
import os
import secrets
import socket
import threading
import time
from uuid import uuid4

import httpx
import psycopg
import pytest
import uvicorn
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.config import Settings
from app.main import app


@pytest.fixture(scope="session")
def server():
    url = os.environ["TEST_DATABASE_URL"]
    if not conninfo_to_dict(url)["dbname"].endswith("_test"):
        pytest.fail("Use a separate database ending in _test")
    schema = "test_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as db:
        db.execute("CREATE EXTENSION IF NOT EXISTS cube")
        db.execute("CREATE EXTENSION IF NOT EXISTS earthdistance")
        db.execute(f"CREATE SCHEMA {schema}")
    app.state.settings = Settings(
        dsn=make_conninfo(url, options=f"-c search_path={schema},public"),
        jwt_key=secrets.token_hex(32), webhook_secret=secrets.token_hex(32),
        evaluation=True, demo=True, workers=0, support_per_minute=3,
    )
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    service = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none"))
    thread = threading.Thread(target=service.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        for _ in range(300):
            if service.started:
                break
            time.sleep(0.05)
        assert service.started
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=12, trust_env=False) as client:
            yield client
    finally:
        service.should_exit = True
        thread.join(timeout=15)
        with psycopg.connect(url, autocommit=True) as db:
            db.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture
def client(server):
    with app.state.db.transaction() as conn:
        conn.execute("TRUNCATE actors CASCADE")
    yield server
