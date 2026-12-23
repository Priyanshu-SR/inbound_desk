import json

import httpx
import pytest

from inbound_desk import worker
from inbound_desk.models import Lead
from inbound_desk.providers import PermanentProviderError, Providers, TemporaryProviderError, company_domain
from tests.conftest import make_lead


@pytest.fixture(autouse=True)
def no_alert_settings(monkeypatch):
    for name in ("RESEND_API_KEY", "ALERT_EMAIL", "SLACK_WEBHOOK_URL"):
        monkeypatch.setenv(name, "")


def lead(**changes):
    return Lead.model_validate(make_lead(**changes))


def test_apollo_gets_only_the_domain_and_keeps_only_known_fields():
    def respond(request):
        assert request.headers["X-Api-Key"] == "apollo-test-token"
        assert dict(request.url.params) == {"domain": "vendor.com"} and not request.content
        return httpx.Response(200, json={"organization": {"primary_domain": "www.vendor.com", "name": "Vendor Inc",
                              "industry": "Computer Software", "estimated_num_employees": 55, "extra": "dropped"}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        company = Providers(client, apollo_key="apollo-test-token").enrich_company("vendor.com")
    assert company == {"name": "Vendor Inc", "industry": "Computer Software", "employees": 55}


@pytest.mark.parametrize("exists", [True, False])
def test_hubspot_updates_or_creates_without_renaming_people(exists):
    sent = []

    def respond(request):
        assert request.headers["Authorization"] == "Bearer hubspot-test-token"
        sent.append((request.method, request.url.raw_path.decode(), json.loads(request.content)["properties"]))
        if request.method == "PATCH" and not exists:
            return httpx.Response(404, json={})
        return httpx.Response(201, json={"id": "123"})

    person = lead(name="Maya van Berg", email="Maya+jobs@Vendor.com", message="Hi")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert Providers(client, hubspot_token="hubspot-test-token").save_contact(person, "Networking") == "123"
    latest = {"message": "Hi", "inbound_desk_category": "Networking"}
    # An existing contact keeps its name and company, because anyone can type any email into the form.
    assert sent[0] == ("PATCH", "/crm/objects/2026-09/contacts/maya%2Bjobs%40vendor.com?idProperty=email", latest)
    assert sent[1:] == ([] if exists else [("POST", "/crm/objects/2026-09/contacts", {
        "email": "maya+jobs@vendor.com", "firstname": "Maya", "lastname": "van Berg", "company": "Vendor", **latest})])


@pytest.mark.parametrize(("email", "company", "expected"), [
    ("jo@acme.com", "Acme", ("acme.com", None)),
    ("jo@live.acme.io", "Acme", ("live.acme.io", None)),
    ("jo@gmail.com", "Acme", (None, "personal_email")),
    ("jo@yahoo.co.in", "Acme", (None, "personal_email")),
    ("jo@proton.me", "Acme", (None, "personal_email")),
    ("jo@acme.com", "Self employed", (None, "self_employed")),
    ("jo@acme.com", "self-employed", (None, "self_employed")),
    ("jo@acme.example", "Acme", (None, "not_found")),
])
def test_only_work_emails_are_looked_up(email, company, expected):
    assert company_domain(lead(email=email, company=company)) == expected


@pytest.mark.parametrize("changes", [
    {"email": "not-an-email"}, {"email": "a b@acme.com"}, {"email": "jo@acme"}, {"email": "jo@acme.com\nBcc: x@y.com"},
    {"email": "jo/../x@acme.com"}, {"name": " "}, {"name": "Jo\nSubject"}, {"name": "x" * 101}, {"company": ""},
    {"message": " "}, {"message": "x" * 2001}, {"message": None}, {"extra": "field"},
])
def test_invalid_forms_are_rejected(changes):
    with pytest.raises(ValueError):
        lead(**changes)


@pytest.mark.parametrize(("status", "headers", "body", "error", "code", "delay"), [
    (429, {"Retry-After": "120"}, {}, TemporaryProviderError, "apollo_retries_exhausted", 120),
    (503, {"Retry-After": "999999"}, {}, TemporaryProviderError, "apollo_retries_exhausted", 86400),
    (403, {}, {"message": "private provider data"}, PermanentProviderError, "apollo_access_denied", 0),
    (200, {}, {"message": "private provider data"}, PermanentProviderError, "apollo_invalid_response", 0),
])
def test_provider_error_has_bounded_retry_and_redacted_details(status, headers, body, error, code, delay):
    def respond(_):
        return httpx.Response(status, headers=headers, json=body)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(error) as exc:
            Providers(client, apollo_key="mock").enrich_company("vendor.com")
    assert (exc.value.code, exc.value.retry_after) == (code, delay)
    assert "private provider data" not in str(exc.value)


def test_provider_settings_require_an_explicit_opt_in(monkeypatch):
    monkeypatch.setenv("APOLLO_ENABLED", "0")
    monkeypatch.setenv("HUBSPOT_ENABLED", "0")
    monkeypatch.setenv("HUBSPOT_ACCESS_TOKEN", "example-token")
    assert Providers.from_environment(None).hubspot_token is None
    monkeypatch.setenv("HUBSPOT_ENABLED", "1")
    assert Providers.from_environment(None).hubspot_token == "example-token"
    monkeypatch.delenv("HUBSPOT_ACCESS_TOKEN")
    with pytest.raises(RuntimeError, match="HUBSPOT_ACCESS_TOKEN"):
        Providers.from_environment(None)


def test_apollo_budget_configuration(monkeypatch):
    monkeypatch.setenv("APOLLO_ENABLED", "1")
    monkeypatch.setenv("APOLLO_API_KEY", "mock")
    monkeypatch.setenv("HUBSPOT_ENABLED", "0")
    monkeypatch.setenv("APOLLO_CREDIT_BUDGET", "0")
    assert Providers.from_environment(None).apollo_budget == 0
    for invalid in ("unlimited", "31"):
        monkeypatch.setenv("APOLLO_CREDIT_BUDGET", invalid)
        with pytest.raises(RuntimeError, match="APOLLO_CREDIT_BUDGET"):
            Providers.from_environment(None)


@pytest.mark.parametrize("status", [403, 429, 503])
def test_a_broken_lookup_never_blocks_a_lead(monkeypatch, status):
    monkeypatch.setattr(worker, "apollo_company", lambda service, domain: (service.enrich_company(domain), "found"))
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status))) as client:
        decision = worker.decide(lead(email="jo@acme.com", message="We're hiring"), Providers(client, apollo_key="mock"))
    assert (decision["category"], decision["company"], decision["lookup"]) == ("Job offer", None, "unavailable")


def test_personal_emails_never_reach_apollo():
    transport = httpx.MockTransport(lambda _: pytest.fail("Unexpected request"))
    with httpx.Client(transport=transport) as client:
        assert worker.decide(lead(email="jo@gmail.com"), Providers(client, apollo_key="mock"))["lookup"] == "personal_email"
