import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from threading import enumerate as enumerate_threads
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from inbound_desk import worker
from inbound_desk.alerts import Alerts
from inbound_desk.api import app
from inbound_desk.config import DEFAULT_SOURCE
from inbound_desk.db import database
from inbound_desk.models import Lead
from inbound_desk.providers import Providers
from inbound_desk.send_lead import send_lead
from inbound_desk.worker import tick
from tests.conftest import bearer, make_lead

PAYLOAD = make_lead(message="What are your hourly rates?")


def post(api, payload, source=DEFAULT_SOURCE):
    return send_lead(api, payload, source, os.environ["WEBHOOK_SECRET"])


def test_rejected_requests(api):
    assert api.post(f"/v1/sources/{DEFAULT_SOURCE}/leads", json={}).status_code == 401
    assert post(api, {"message": "invalid"}).status_code == 422
    assert post(api, PAYLOAD).status_code == 503
    assert api.get(f"/v1/jobs/{uuid4()}").status_code == 401
    assert api.get("/health/live").json() == {"status": "live"}
    ready = api.get("/health/ready")
    assert ready.status_code == 503
    assert ready.headers["Cache-Control"] == "no-store"


def test_api_needs_a_password_and_a_different_secret(api, monkeypatch):
    monkeypatch.setenv("LEAD_SOURCE", "website")
    monkeypatch.setenv("WEBHOOK_SECRET", os.environ["CONSOLE_PASSWORD"])
    with pytest.raises(RuntimeError, match="different"), TestClient(app):
        pass


def test_api_rejects_invalid_fields_without_echoing_input(api):
    lead = dict(PAYLOAD, message="invalid\x00message")
    assert post(api, lead).json() == {"detail": "invalid_lead"}
    headers = bearer()
    for path in ("/v1/jobs/invalid-id", "/v1/jobs?category=invalid"):
        response = api.get(path, headers=headers)
        assert response.status_code == 422
        assert response.json() == {"detail": "invalid_request"}


@pytest.fixture
def lead_payload(broker):
    payload = dict(PAYLOAD, event_id=uuid4().hex)
    yield payload
    with database() as conn:
        conn.execute("""DELETE FROM inbound.audit WHERE job_id IN (
            SELECT job_id FROM inbound.jobs WHERE source=%s AND event_id=%s)""", (DEFAULT_SOURCE, payload["event_id"]))
        conn.execute("DELETE FROM inbound.jobs WHERE source=%s AND event_id=%s", (DEFAULT_SOURCE, payload["event_id"]))


def read_job(api, job_id):
    read = api.get(f"/v1/jobs/{job_id}", headers=bearer())
    assert read.status_code == 200
    return read.json()


def audit_states(job_id):
    with database() as conn:
        rows = conn.execute("SELECT state FROM inbound.audit WHERE job_id=%s ORDER BY id", (job_id,)).fetchall()
    return [row["state"] for row in rows]


def test_signed_delivery_through_worker(api, broker, lead_payload):
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: post(api, lead_payload), range(4)))
    assert sorted(response.status_code for response in responses) == [200, 200, 200, 202]
    job_ids = {response.json()["job_id"] for response in responses}
    assert len(job_ids) == 1
    job_id = job_ids.pop()
    assert post(api, dict(lead_payload, message="changed")).status_code == 409
    broker.rpush(worker.QUEUE, job_id, job_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: tick(broker), range(2)))
    job = read_job(api, job_id)
    assert (job["status"], job["attempt_count"]) == ("completed", 1)
    assert (job["category"], job["decision"]["lookup"], job["hubspot"]) == ("Paid project", "off", None)
    assert audit_states(job_id) == ["queued", "processing", "completed"]


def make_due(job_id):
    with database() as conn:
        conn.execute("""UPDATE inbound.jobs SET next_dispatch=now()-interval '1 second',
                     lease_until=lease_until-interval '2 minutes' WHERE job_id=%s""", (job_id,))


@pytest.mark.parametrize(("failure", "recover", "expected_attempts", "expected_error"), [
    (worker.TemporaryProviderError, True, 2, None),
    (worker.TemporaryProviderError, False, 3, "provider_retries_exhausted"),
    (worker.PermanentProviderError, False, 1, "provider_rejected"),
    # An unexpected bug is retried and then parked. It must never stop the worker.
    (KeyError, True, 2, None),
    (KeyError, False, 3, "internal_error"),
])
def test_provider_failure(api, broker, lead_payload, monkeypatch, failure, recover, expected_attempts, expected_error):
    job_id = post(api, lead_payload).json()["job_id"]

    def fail(*_):
        raise failure("provider response must stay private")

    original = worker.decide
    monkeypatch.setattr(worker, "decide", fail)
    for attempt in range(1, expected_attempts + 1):
        if attempt == 2 and recover:
            monkeypatch.setattr(worker, "decide", original)
        tick(broker)
        job = read_job(api, job_id)
        assert job["attempt_count"] == attempt
        if attempt < expected_attempts:
            assert job["status"] == "retry_wait"
            worker.process(job_id)
            assert read_job(api, job_id)["attempt_count"] == attempt
            make_due(job_id)
    assert job["status"] == ("completed" if recover else "failed")
    assert job.get("error_code") == expected_error
    assert "provider response" not in str(job)


def test_recovers_lost_notification_and_expired_lease(api, broker, lead_payload):
    job_id = post(api, lead_payload).json()["job_id"]
    worker.dispatch(broker)
    assert broker.lpop(worker.QUEUE).decode() == job_id
    make_due(job_id)
    worker.dispatch(broker)
    assert broker.lpop(worker.QUEUE).decode() == job_id
    assert worker.claim(job_id)["attempt_count"] == 1
    make_due(job_id)
    worker.dispatch(broker)
    assert read_job(api, job_id)["status"] == "retry_wait"
    make_due(job_id)
    worker.dispatch(broker)
    assert worker.claim(job_id)["attempt_count"] == 2
    assert not worker.save_decision(job_id, 1, {"category": "stale"})
    worker.finish(job_id, 1, "completed", hubspot={"contact_id": "stale"})
    assert read_job(api, job_id)["status"] == "processing"
    assert worker.save_decision(job_id, 2, {"category": "Paid project"})
    worker.finish(job_id, 2, "completed", hubspot={"contact_id": "7"})
    job = read_job(api, job_id)
    assert (job["category"], job["hubspot"]) == ("Paid project", {"contact_id": "7"})
    assert audit_states(job_id) == ["queued", "processing", "retry_wait", "queued", "processing", "completed"]


def test_repeated_worker_loss_exhausts_attempts(api, broker, lead_payload):
    job_id = post(api, lead_payload).json()["job_id"]
    for attempt in range(1, 4):
        assert worker.claim(job_id)["attempt_count"] == attempt
        make_due(job_id)
        worker.dispatch(broker)
        if attempt < 3:
            make_due(job_id)
            worker.dispatch(broker)
    job = read_job(api, job_id)
    assert (job["status"], job["attempt_count"], job["error_code"]) == ("failed", 3, "lease_expired")


def test_hubspot_retries_without_repeating_the_lookup(api, broker, monkeypatch):
    source = "integration"
    monkeypatch.setenv("LEAD_SOURCE", source)
    payload = make_lead(email="maya@vendor.com", message="We're hiring")
    assert api.get("/health/ready").json() == {"status": "ready"}
    assert post(api, payload).status_code == 401
    job_id = post(api, payload, source).json()["job_id"]
    requests = []

    def respond(request):
        requests.append((request.method, request.url.host))
        if request.url.host == "api.apollo.io":
            return httpx.Response(200, json={"organization": {"primary_domain": "vendor.com", "name": "Vendor"}})
        if len(requests) == 2:
            return httpx.Response(429, headers={"Retry-After": "90"})
        assert json.loads(request.content)["properties"]["inbound_desk_category"] == "Job offer"
        return httpx.Response(200, json={"id": "42"})

    try:
        assert worker.claim(job_id) is None
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            providers = Providers(client, apollo_key="mock", hubspot_token="mock", apollo_budget=10**9)
            worker.tick(broker, source, providers)
            job = read_job(api, job_id)
            assert (job["status"], job["category"]) == ("retry_wait", "Job offer")
            with database() as conn:
                pending = conn.execute("SELECT next_dispatch > now() + interval '60 seconds' AS waiting "
                                       "FROM inbound.jobs WHERE job_id=%s", (job_id,)).fetchone()
            assert pending["waiting"]
            make_due(job_id)
            worker.tick(broker, source, providers)
        job = read_job(api, job_id)
        assert (job["status"], job["attempt_count"], job["hubspot"]["contact_id"]) == ("completed", 2, "42")
        assert job["decision"]["company"] == {"name": "Vendor"}
        assert requests == [("GET", "api.apollo.io"), ("PATCH", "api.hubapi.com"), ("PATCH", "api.hubapi.com")]
        monkeypatch.setenv("LEAD_SOURCE", DEFAULT_SOURCE)
        assert api.get(f"/v1/jobs/{job_id}", headers=bearer()).status_code == 404
    finally:
        broker.delete(worker.queue_name(source))
        with database() as conn:
            conn.execute("DELETE FROM inbound.audit WHERE job_id=%s", (job_id,))
            conn.execute("DELETE FROM inbound.jobs WHERE job_id=%s", (job_id,))
            conn.execute("DELETE FROM inbound.apollo_company_cache WHERE domain='vendor.com'")


def test_apollo_budget_and_cache_are_shared_by_workers(broker):
    domain = f"budget-{uuid4().hex}.com"
    other = f"budget-{uuid4().hex}.com"
    entered = Event()
    release = Event()
    requests = []
    with database() as conn:
        used = conn.execute("SELECT requests FROM inbound.apollo_budget WHERE singleton").fetchone()["requests"]

    def respond(request):
        requests.append(request.url.params["domain"])
        entered.set()
        assert release.wait(5)
        return httpx.Response(200, json={"organization": None})

    try:
        with (httpx.Client(transport=httpx.MockTransport(respond)) as client,
              ThreadPoolExecutor(max_workers=1) as pool):
            providers = Providers(client, apollo_key="mock", apollo_budget=used + 1)
            pending = pool.submit(worker.apollo_company, providers, domain)
            try:
                assert entered.wait(5)
                with pytest.raises(worker.TemporaryProviderError) as exc:
                    worker.apollo_company(providers, domain)
                assert exc.value.code == "apollo_lookup_in_progress"
                assert worker.apollo_company(providers, other) == (None, "budget_used")
            finally:
                release.set()
            assert pending.result() == (None, "not_found")
            assert worker.apollo_company(providers, domain) == (None, "not_found")
            assert requests == [domain]
        with database() as conn:
            assert conn.execute("SELECT requests FROM inbound.apollo_budget WHERE singleton").fetchone()["requests"] == used + 1
    finally:
        with database() as conn:
            conn.execute("DELETE FROM inbound.apollo_company_cache WHERE domain IN (%s,%s)", (domain, other))


def test_alert_goes_out_once_and_before_hubspot(api, broker, lead_payload):
    """HubSpot fails first, so the lead is processed twice. The alert must not repeat."""
    job_id = post(api, lead_payload).json()["job_id"]
    hosts = []

    def respond(request):
        hosts.append(request.url.host)
        if request.url.host == "api.hubapi.com":
            return httpx.Response(503 if hosts.count("api.hubapi.com") == 1 else 200, json={"id": "42"})
        return httpx.Response(200, json={"id": "email"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        providers = Providers(client, hubspot_token="mock", alerts=Alerts(client, resend_key="k", email="me@example.com"))
        tick(broker, providers=providers)
        assert read_job(api, job_id)["status"] == "retry_wait"
        make_due(job_id)
        tick(broker, providers=providers)
        # A category change afterwards is my own action, so it needs no alert either.
        change = {"category": "Networking", "expected_category": "Paid project"}
        assert api.post(f"/v1/jobs/{job_id}/review", json=change, headers=bearer()).status_code == 202
        tick(broker, providers=providers)
    assert hosts == ["api.resend.com", "api.hubapi.com", "api.hubapi.com", "api.hubapi.com"]
    job = read_job(api, job_id)
    assert (job["status"], job["category"], job["alert"]) == ("completed", "Networking", {"channel": "email", "failed": []})
    assert audit_states(job_id).count("alerted") == 1


def test_failed_alerts_never_hold_up_a_lead(api, broker, lead_payload):
    job_id = post(api, lead_payload).json()["job_id"]
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as client:
        tick(broker, providers=Providers(client, alerts=Alerts(client, resend_key="k", email="me@example.com")))
    job = read_job(api, job_id)
    assert (job["status"], job["alert"]) == ("completed", {"channel": None, "failed": ["email_status_500"]})
    assert api.get("/v1/system", headers=bearer()).json()["missed_alerts"] >= 1


def test_networking_leads_send_no_alert():
    lead = Lead.model_validate(make_lead(message="Would love to connect"))
    providers = Providers(None, alerts=Alerts(None, slack_url="unused"))
    # Any attempt to send would fail on the missing client.
    worker.send_alert(uuid4(), 1, {"review": None, "alert": None}, lead, worker.decide(lead, None), providers)


@pytest.fixture
def hosted(api, broker, monkeypatch):
    """The API started the way the free host runs it, on the demo source so nothing external is called."""
    monkeypatch.setenv("RUN_WORKER", "1")
    monkeypatch.setenv("LEAD_SOURCE", "demo")
    monkeypatch.setenv("REDIS_URL", os.environ["TEST_REDIS_URL"])
    yield
    broker.delete(worker.queue_name("demo"))
    with database() as conn:
        conn.execute("DELETE FROM inbound.audit a USING inbound.jobs j WHERE a.job_id=j.job_id AND j.source='demo'")
        conn.execute("DELETE FROM inbound.jobs WHERE source='demo'")
        conn.execute("DELETE FROM inbound.workers WHERE source='demo'")


def test_api_can_run_the_worker_itself(hosted):
    with TestClient(app, base_url="http://localhost") as client:
        job_id = post(client, make_lead(message="We're hiring"), "demo").json()["job_id"]
        deadline = time.monotonic() + 15
        while (job := read_job(client, job_id))["status"] != "completed" and time.monotonic() < deadline:
            time.sleep(.1)
    assert (job["status"], job["category"]) == ("completed", "Job offer")
    assert "worker" not in [thread.name for thread in enumerate_threads()]


def test_a_crashed_worker_takes_the_service_down(hosted, monkeypatch):
    killed = Event()
    monkeypatch.setattr(worker, "run", lambda stop: 1 / 0)
    monkeypatch.setattr(worker.os, "kill", lambda pid, sig: killed.set())
    with worker.background():
        assert killed.wait(5)
