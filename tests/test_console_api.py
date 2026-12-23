import json
import os
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from inbound_desk import demo, worker
from inbound_desk.api import app
from inbound_desk.auth import CSRF_HEADER, SESSION_COOKIE, issue_session, valid_session
from inbound_desk.db import database
from inbound_desk.providers import Providers
from inbound_desk.send_lead import send_lead
from tests.conftest import bearer, make_lead

@pytest.fixture
def source(api, broker, monkeypatch):
    """A private source per test, so totals are exact."""
    name = "t" + uuid4().hex[:12]
    monkeypatch.setenv("LEAD_SOURCE", name)
    yield name
    clear(name)


def clear(name):
    with database() as conn:
        conn.execute("DELETE FROM inbound.audit a USING inbound.jobs j WHERE a.job_id=j.job_id AND j.source=%s", (name,))
        conn.execute("DELETE FROM inbound.jobs WHERE source=%s", (name,))
        conn.execute("DELETE FROM inbound.workers WHERE source=%s", (name,))


def add(api, source, **details):
    response = send_lead(api, make_lead(**details), source, os.environ["WEBHOOK_SECRET"])
    assert response.status_code == 202
    return response.json()["job_id"]


def job(api, job_id):
    return api.get(f"/v1/jobs/{job_id}", headers=bearer()).json()


def test_session_cookie_replaces_the_password(api):
    assert api.get("/v1/session").json() == {"signed_in": False}
    assert api.post("/v1/session", json={"password": "wrong"}).status_code == 401
    response = api.post("/v1/session", json={"password": os.environ["CONSOLE_PASSWORD"]})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert os.environ["CONSOLE_PASSWORD"] not in cookie
    assert api.get("/v1/session").json()["signed_in"]
    api.delete("/v1/session")
    assert api.get("/v1/session").json() == {"signed_in": False}
    remote = TestClient(app, base_url="https://console.example").post(
        "/v1/session", json={"password": os.environ["CONSOLE_PASSWORD"]})
    assert "secure" in remote.headers["set-cookie"].lower()


def test_session_rejects_tampering_expiry_and_a_changed_password(api, monkeypatch):
    cookie = issue_session()
    assert valid_session(cookie)
    assert not valid_session("9" + cookie) and not valid_session("") and not valid_session("a.b")
    monkeypatch.setattr("inbound_desk.auth.time.time", lambda: 4102444800)
    assert not valid_session(cookie)
    monkeypatch.undo()
    monkeypatch.setenv("CONSOLE_PASSWORD", "x" * 40)
    assert not valid_session(cookie)


def test_password_guessing_is_slowed_down(api):
    right = {"password": os.environ["CONSOLE_PASSWORD"]}
    api.post("/v1/session", json=right)
    assert [api.post("/v1/session", json={"password": "guess"}).status_code for _ in range(11)] == [401] * 10 + [429]
    assert api.post("/v1/session", json=right).status_code == 429
    # Someone else's guesses must not end a session that is already open.
    assert api.get("/v1/session").json()["signed_in"]


def test_everything_private_needs_sign_in(api):
    job_id = uuid4()
    for path in ("/v1/jobs", f"/v1/jobs/{job_id}", "/v1/analytics", "/v1/system"):
        assert api.get(path).status_code == 401
    for path in (f"/v1/jobs/{job_id}/retry", f"/v1/jobs/{job_id}/review", "/v1/demo/leads"):
        assert api.post(path).status_code == 401
    api.cookies.set(SESSION_COOKIE, issue_session())
    assert api.post(f"/v1/jobs/{job_id}/retry").json() == {"detail": "missing_console_header"}
    assert api.post(f"/v1/jobs/{job_id}/retry", headers={CSRF_HEADER: "1"}).status_code == 503


def test_an_unset_password_lets_nobody_in(api, monkeypatch):
    monkeypatch.setenv("CONSOLE_PASSWORD", "")
    assert api.post("/v1/session", json={"password": " "}).status_code == 401
    assert api.get("/v1/system", headers={"Authorization": "Bearer "}).status_code == 401


def test_console_page_has_a_strict_policy(api):
    page = api.get("/")
    assert page.status_code == 200 and "unsafe-inline" not in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    assert api.get("/assets/app.js").headers["cache-control"] == "no-cache"
    assert api.get("/assets/../auth.py").status_code == 404
    assert api.get("/assets/%2e%2e/auth.py").status_code == 404


def test_review_updates_hubspot_without_another_lookup(api, broker, source):
    job_id = add(api, source, email="maya@vendor.com")
    calls = []

    def respond(request):
        if request.url.host == "api.apollo.io":
            calls.append("lookup")
            return httpx.Response(200, json={"organization": {"primary_domain": "vendor.com", "name": "Vendor"}})
        calls.append(json.loads(request.content)["properties"]["inbound_desk_category"])
        return httpx.Response(200, json={"id": "42"})

    path = f"/v1/jobs/{job_id}/review"
    change = {"category": "Networking", "expected_category": "Manual Review", "note": "Met at a meetup"}
    try:
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            providers = Providers(client, apollo_key="mock", hubspot_token="mock", apollo_budget=10**9)
            assert api.post(path, json=change, headers=bearer()).status_code == 409
            worker.tick(broker, source, providers)
            assert job(api, job_id)["category"] == "Manual Review"
            assert api.post(path, json=dict(change, category="VIP"), headers=bearer()).status_code == 422
            assert api.post(path, json=change, headers=bearer()).status_code == 202
            assert api.post(path, json=change, headers=bearer()).json() == {"detail": "review_conflict"}
            worker.tick(broker, source, providers)
    finally:
        with database() as conn:
            conn.execute("DELETE FROM inbound.apollo_company_cache WHERE domain='vendor.com'")
    done = job(api, job_id)
    assert calls == ["lookup", "Manual Review", "Networking"]
    assert (done["status"], done["category"], done["decision"]["category"]) == ("completed", "Networking", "Manual Review")
    assert (done["review"]["from"], done["review"]["note"]) == ("Manual Review", "Met at a meetup")
    assert [(e["state"], e["actor"]) for e in done["history"]][3:5] == [("reviewed", "owner"), ("queued", "owner")]


def test_manual_retry_grants_attempts_and_fences_the_old_worker(api, broker, source):
    job_id = add(api, source)
    path = f"/v1/jobs/{job_id}/retry"
    assert api.post(path, headers=bearer()).json() == {"detail": "not_failed"}
    worker.dispatch(broker, source)
    worker.claim(job_id, source)
    worker.finish(job_id, 1, "failed", error_code="hubspot_rejected")
    assert api.post(path, headers=bearer()).status_code == 202
    assert worker.claim(job_id, source)["attempt_count"] == 2
    # A stalled worker still holding attempt 1 must not finish attempt 2.
    worker.finish(job_id, 1, "completed", hubspot={"contact_id": "1"})
    current = job(api, job_id)
    assert (current["status"], current["attempt_limit"], current["hubspot"]) == ("processing", 4, None)
    with database() as conn:
        assert conn.execute("SELECT error_code FROM inbound.jobs WHERE job_id=%s", (job_id,)).fetchone()["error_code"] is None


def test_paging_visits_every_lead_once_and_filters(api, broker, source):
    created = [add(api, source, name=f"Person {number}", company=f"Firm {number}") for number in range(5)]
    with database() as conn:  # Equal timestamps are the hard case for keyset paging.
        conn.execute("UPDATE inbound.jobs SET received_at=now() WHERE source=%s", (source,))
    seen, cursor = [], None
    while True:
        page = api.get("/v1/jobs", params={"limit": 2, **({"cursor": cursor} if cursor else {})}, headers=bearer()).json()
        seen += [item["job_id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert sorted(seen) == sorted(created) and len(seen) == 5
    for search in ("person 3", "FIRM 3"):
        found = api.get("/v1/jobs", params={"search": search}, headers=bearer()).json()["items"]
        assert [item["job_id"] for item in found] == [created[3]]
    assert len(api.get("/v1/jobs", params={"search": "maya@vendor"}, headers=bearer()).json()["items"]) == 5
    for invalid in ("nonsense", "eHx5", "MjAyNi0xMi0yMnx4"):
        assert api.get("/v1/jobs", params={"cursor": invalid}, headers=bearer()).status_code == 422


def test_reports_are_source_scoped_and_consistent(api, broker, source):
    providers = demo.SyntheticProviders()
    for details in ({"message": "We're hiring"}, {"message": "What is your day rate?"}, {"message": "Hello"},
                    {"message": "We're hiring", "email": "rejected@freemail.example"}):
        add(api, source, **details)
        worker.tick(broker, source, providers)
    add(api, source)
    report = api.get("/v1/analytics?days=7", headers=bearer()).json()
    assert report["current"] == {"received": 5, "job_offer": 2, "paid_project": 1, "networking": 0, "manual_review": 1,
                                 "disqualified": 0, "decided": 4, "automatic": 3}
    assert report["previous"]["received"] == 0
    assert len(report["daily"]) == 7
    assert sum(sum(value for key, value in day.items() if key != "day") for day in report["daily"]) == 5
    assert report["review_reasons"] == [{"reason": "no_match", "leads": 1}]
    assert report["waiting"]["leads"] == 1
    assert api.get("/v1/analytics?days=8", headers=bearer()).status_code == 422
    worker.heartbeat(source, uuid4(), worker.integrations_for(providers))
    state = api.get("/v1/system", headers=bearer()).json()
    assert state["queue"] == {"queued": 1, "processing": 0, "retry_wait": 0, "failed": 1}
    assert state["workers"][0]["online"] and state["workers"][0]["integrations"]["crm"] == "simulated"
    assert state["failures"][0]["error_code"] == "hubspot_rejected"


def test_demo_tools_only_work_on_the_demo_source(api, broker, source, monkeypatch):
    assert api.post("/v1/demo/leads", headers=bearer()).status_code == 404
    monkeypatch.setattr("sys.argv", ["demo"])
    with pytest.raises(SystemExit, match="LEAD_SOURCE=demo"):
        demo.main()
    kept = add(api, source)
    monkeypatch.setenv("LEAD_SOURCE", "demo")
    try:
        assert demo.seed_history() == demo.seed_history() > 100
        created = api.post("/v1/demo/leads", headers=bearer())
        assert created.status_code == 202
        worker.process(created.json()["job_id"], "demo", demo.SyntheticProviders())
        result = job(api, created.json()["job_id"])
        assert (result["status"], result["category"], result["hubspot"]["simulated"]) == ("completed", "Job offer", True)
    finally:
        clear("demo")
    monkeypatch.setenv("LEAD_SOURCE", source)
    assert job(api, kept)["status"] == "queued"
