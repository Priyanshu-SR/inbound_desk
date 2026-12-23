import json

import httpx
import pytest

from inbound_desk.alerts import Alerts
from inbound_desk.models import Lead
from tests.conftest import make_lead

SLACK = "https://hooks.slack.com/services/T000/B000/secret"
DECISION = {"category": "Job offer", "company": {"name": "Vendor Inc", "industry": "Software", "employees": 1200}}


def send(respond, *, message="We're hiring", **settings):
    requests = []

    def handle(request):
        requests.append(request)
        return respond(request)

    lead = Lead.model_validate(make_lead(message=message))
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        alerts = Alerts(client, resend_key="re_test", email="me@example.com", slack_url=SLACK, **settings)
        return alerts.send("job-1", lead, DECISION), requests


def test_email_has_the_details_and_replies_go_to_the_person():
    result, requests = send(lambda _: httpx.Response(200, json={"id": "1"}), console_url="https://desk.example")
    assert result == {"channel": "email", "failed": []} and len(requests) == 1
    assert requests[0].headers["Idempotency-Key"] == "lead-job-1"
    assert json.loads(requests[0].content) == {
        "from": "Inbound Desk <onboarding@resend.dev>", "to": ["me@example.com"], "reply_to": "maya@vendor.example",
        "subject": "Job offer: Maya Lindqvist (Vendor)",
        "text": "From: Maya Lindqvist <maya@vendor.example>\nCompany: Vendor\nApollo: Vendor Inc, Software, 1,200 employees"
                "\n\nWe're hiring\n\nOpen in Inbound Desk: https://desk.example/#/leads?job=job-1"}


@pytest.mark.parametrize("problem", [403, 429, 500, "offline"])
def test_slack_takes_over_when_email_fails(problem):
    def respond(request):
        if request.url.host == "hooks.slack.com":
            return httpx.Response(200, text="ok")
        if problem == "offline":
            raise httpx.ConnectError("private")
        return httpx.Response(problem, json={"message": "private"})

    result, requests = send(respond, message="Hi <!channel> & <https://bad.example|click>")
    assert result == {"channel": "slack", "failed": ["email_unreachable" if problem == "offline" else f"email_status_{problem}"]}
    text = json.loads(requests[1].content)["text"]
    assert "Hi &lt;!channel&gt; &amp; &lt;https://bad.example|click&gt;" in text


def test_both_channels_failing_reports_codes_without_secrets():
    result, _ = send(lambda _: httpx.Response(500, text="private"))
    assert result == {"channel": None, "failed": ["email_status_500", "slack_status_500"]}


def test_settings(monkeypatch):
    def configure(**values):
        for name in ("RESEND_API_KEY", "ALERT_EMAIL", "SLACK_WEBHOOK_URL", "ALERT_FROM", "CONSOLE_URL", "RENDER_EXTERNAL_URL"):
            monkeypatch.setenv(name, values.get(name, ""))
        return Alerts.from_environment(None)

    assert configure() is None
    assert configure(SLACK_WEBHOOK_URL=SLACK).channels == ["slack"]
    assert configure(RESEND_API_KEY="re_x", ALERT_EMAIL="me@example.com", SLACK_WEBHOOK_URL=SLACK).channels == ["email", "slack"]
    assert configure(SLACK_WEBHOOK_URL=SLACK, RENDER_EXTERNAL_URL="https://x.onrender.com").console_url == "https://x.onrender.com"
    for invalid in ({"RESEND_API_KEY": "re_x"}, {"SLACK_WEBHOOK_URL": "SLACK_WEBHOOK_URL=paste-the-link-here"},
                    {"SLACK_WEBHOOK_URL": "https://hooks.slack.com.evil.example/services/x"}):
        with pytest.raises(RuntimeError) as error:
            configure(**invalid)
        assert "evil" not in str(error.value)
