import signal

import pytest

import run_demo
from run_demo import console_password


def test_ctrl_c_during_startup_still_records_the_service(monkeypatch):
    def popen(*_, **__):
        signal.raise_signal(signal.SIGINT)
        return "service"

    started = []
    monkeypatch.setattr(run_demo.subprocess, "Popen", popen)
    with pytest.raises(KeyboardInterrupt):
        run_demo.start(started.append, "command")
    assert started == ["service"]


def test_demo_uses_the_configured_password():
    assert console_password({"CONSOLE_PASSWORD": "p" * 16}) == ("p" * 16, True)


def test_demo_replaces_a_missing_or_short_password():
    for settings in ({}, {"CONSOLE_PASSWORD": "short"}):
        password, configured = console_password(settings)
        assert not configured and len(password) >= 16
