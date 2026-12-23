import os
import secrets
from uuid import uuid4

import pytest
import redis
from fastapi.testclient import TestClient

from inbound_desk import auth
from inbound_desk.api import app
from inbound_desk.config import DEFAULT_SOURCE
from inbound_desk.db import migrate


def make_lead(**changes):
    return {"event_id": uuid4().hex, "name": "Maya Lindqvist", "email": "maya@vendor.example", "company": "Vendor",
            "message": "Hello", **changes}


def bearer():
    return {"Authorization": "Bearer " + os.environ["CONSOLE_PASSWORD"]}


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("LEAD_SOURCE", DEFAULT_SOURCE)
    monkeypatch.setenv("RUN_WORKER", "0")
    for name in ("WEBHOOK_SECRET", "CONSOLE_PASSWORD"):
        monkeypatch.setenv(name, secrets.token_hex(32))
    # Never fall through to a developer's .env database.
    monkeypatch.setenv("DATABASE_URL", "")
    for name in ("RESEND_API_KEY", "ALERT_EMAIL", "SLACK_WEBHOOK_URL"):
        monkeypatch.setenv(name, "")
    auth._failures.clear()
    return TestClient(app, base_url="http://localhost")


@pytest.fixture
def storage(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable database")
    monkeypatch.setenv("DATABASE_URL", url)
    migrate()


@pytest.fixture
def broker(api, storage, monkeypatch):
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_REDIS_URL to a disposable Redis")
    queue = "test:" + uuid4().hex
    monkeypatch.setattr("inbound_desk.worker.QUEUE", queue)
    client = redis.Redis.from_url(url)
    try:
        yield client
    finally:
        client.delete(queue)
        client.close()
