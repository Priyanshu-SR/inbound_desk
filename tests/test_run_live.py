import pytest

from run_live import check_settings, local_redis_port


@pytest.mark.parametrize("url,port", [
    ("redis://127.0.0.1:6379/0", 6379), ("redis://localhost", 6379), ("redis://127.0.0.1:7000", 7000),
    ("redis://cache.example.com:6379", None), ("rediss://127.0.0.1:6379", None), ("redis://:secret@127.0.0.1", None),
])
def test_only_starts_a_plain_local_redis(url, port):
    assert local_redis_port(url) == port


@pytest.fixture
def live_settings(monkeypatch):
    for name, value in {"LEAD_SOURCE": "website", "DATABASE_URL": "postgresql://unused", "REDIS_URL": "redis://unused",
                        "WEBHOOK_SECRET": "w" * 32, "CONSOLE_PASSWORD": "p" * 16,
                        "APOLLO_ENABLED": "0", "HUBSPOT_ENABLED": "1", "RESEND_API_KEY": "", "ALERT_EMAIL": "",
                        "SLACK_WEBHOOK_URL": ""}.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def test_reports_enabled_providers(live_settings):
    assert check_settings() == ["HubSpot"]
    live_settings.setenv("RESEND_API_KEY", "re_test")
    live_settings.setenv("ALERT_EMAIL", "me@example.com")
    assert check_settings() == ["HubSpot", "email alerts"]


@pytest.mark.parametrize("name,value", [("LEAD_SOURCE", "demo"), ("DATABASE_URL", ""), ("CONSOLE_PASSWORD", "short"),
                                        ("HUBSPOT_ENABLED", "yes"),
                                        ("ALERT_EMAIL", "me@example.com"), ("SLACK_WEBHOOK_URL", "https://example.com/hook")])
def test_refuses_unusable_settings(live_settings, name, value):
    live_settings.setenv(name, value)
    with pytest.raises(SystemExit):
        check_settings()
