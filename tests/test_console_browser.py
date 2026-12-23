"""Drives the real console, API and worker in a browser. Skipped when Playwright is not installed."""
import os
import socket
import threading
import time

import pytest

playwright = pytest.importorskip("playwright.sync_api")
import redis  # noqa: E402
import uvicorn  # noqa: E402

from inbound_desk import demo, worker  # noqa: E402
from inbound_desk.api import app  # noqa: E402
from tests.test_console_api import clear  # noqa: E402


@pytest.fixture
def console(api, broker, monkeypatch):
    monkeypatch.setenv("LEAD_SOURCE", "demo")
    demo.seed_history()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
    stop = threading.Event()

    def work():
        providers = demo.SyntheticProviders()
        while not stop.is_set():
            try:
                worker.tick(broker, "demo", providers)
            except redis.RedisError:  # The real worker loop also survives a queue timeout.
                stop.wait(.5)

    threads = [threading.Thread(target=server.run), threading.Thread(target=work)]
    for thread in threads:
        thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(.05)
        yield f"http://127.0.0.1:{port}/"
    finally:
        stop.set()
        server.should_exit = True
        for thread in threads:
            thread.join(10)
        clear("demo")


@pytest.fixture
def page():
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(channel=os.getenv("BROWSER_CHANNEL") or None)
        page = browser.new_page(viewport={"width": 1366, "height": 850})
        page.set_default_timeout(10_000)
        page.problems = []
        page.on("pageerror", lambda error: page.problems.append(str(error)))
        page.on("console", lambda message: message.type == "error" and page.problems.append(message.text))
        yield page
        browser.close()


def sign_in(page, url):
    page.goto(url)
    page.get_by_label("Password").fill(os.environ["CONSOLE_PASSWORD"])
    page.get_by_role("button", name="Sign in").click()
    page.locator(".tiles").wait_for()


def test_a_lead_from_arrival_to_review_and_retry(console, page):
    expect = playwright.expect
    sign_in(page, console)
    page.get_by_role("button", name="Send test lead").click()
    drawer = page.get_by_role("complementary", name="Lead details")
    expect(drawer.get_by_role("heading", name="Maya Lindqvist")).to_be_visible()
    expect(drawer.get_by_text("Job offer: matched phrases in the message.")).to_be_visible()
    expect(drawer.locator("mark").first).to_have_text("We're hiring")
    expect(drawer.get_by_text("Software Development")).to_be_visible()
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()

    page.get_by_role("link", name="Review").click()
    queue = page.locator(".queue li")
    expect(queue.first).to_be_visible()
    waiting = queue.count()
    page.get_by_label("Note (optional)").fill("Checked by phone")
    page.get_by_role("button", name="Networking").click()
    expect(queue).to_have_count(waiting - 1)

    page.goto(console + "#/leads?status=failed")
    page.locator(".row-link").first.click()
    page.get_by_role("button", name="Retry lead").click()
    # HubSpot still refuses the contact, so the retry fails again with the same explanation.
    expect(drawer.get_by_text("retry requested")).to_be_visible()
    expect(drawer.get_by_role("button", name="Retry lead")).to_be_visible()
    assert page.problems == []


def test_empty_console_explains_itself(console, page):
    clear("demo")
    page.goto(console)
    page.get_by_label("Password").fill(os.environ["CONSOLE_PASSWORD"])
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("No leads yet").wait_for()
    page.get_by_role("link", name="Review").click()
    page.get_by_text("Nothing to review").wait_for()
    assert "null" not in page.locator("#view").inner_text()
    assert page.problems == []


def test_every_view_fits_a_phone(console, page):
    sign_in(page, console)
    page.set_viewport_size({"width": 390, "height": 800})
    for view in ("overview", "review", "leads", "system"):
        page.goto(console + "#/" + view)
        page.wait_for_timeout(300)
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, view
    assert page.problems == []
