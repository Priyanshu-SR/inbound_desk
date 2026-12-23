"""Run the API, worker and Redis together on this computer, using the settings in .env.

This is the live setup. New leads can use Apollo lookups, write to HubSpot and send
alerts when those are set up.
An already running Redis is reused and left running. Ctrl+C stops everything this script started.
"""
import argparse
import os
import socket
import subprocess
import sys
import time
import webbrowser
from urllib.parse import urlsplit

import redis

from inbound_desk.alerts import Alerts
from inbound_desk.auth import validate_secrets
from inbound_desk.config import enabled, is_demo, lead_source, validate_source
from run_demo import STATE, exit_cleanly_on_signals, find, start, stop, wait_ready


def redis_running(url):
    try:
        with redis.Redis.from_url(url, protocol=2, socket_connect_timeout=2, socket_timeout=2) as client:
            return bool(client.ping())
    except (redis.ConnectionError, redis.TimeoutError):
        return False


def local_redis_port(url):
    """The port to start Redis on, or None when the URL is not a plain server on this computer."""
    parts = urlsplit(url)
    if parts.scheme != "redis" or parts.hostname not in {"127.0.0.1", "localhost"} or parts.password:
        return None
    return parts.port or 6379


def port_in_use(port):
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def check_settings():
    if is_demo():
        raise SystemExit("LEAD_SOURCE is demo. Use run_demo.py for the demo, or set a live source in .env.")
    if not os.getenv("DATABASE_URL") or not os.getenv("REDIS_URL"):
        raise SystemExit("Set DATABASE_URL and REDIS_URL in .env.")
    try:
        validate_source()
        validate_secrets()
        live = [name for name, flag in (("Apollo", "APOLLO_ENABLED"), ("HubSpot", "HUBSPOT_ENABLED")) if enabled(flag)]
        alerts = Alerts.from_environment(None)
        return live + [f"{channel} alerts" for channel in (alerts.channels if alerts else [])]
    except RuntimeError as error:
        raise SystemExit(str(error)) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    live = check_settings()
    if port_in_use(args.port):
        raise SystemExit(f"Port {args.port} is already in use. Stop the demo or API running there, or pass --port.")
    exit_cleanly_on_signals()
    processes = {}

    def run(name, *command, **kwargs):
        return start(lambda process: processes.update({name: process}), *command, **kwargs)

    try:
        url = os.environ["REDIS_URL"]
        if redis_running(url):
            print("Redis     already running, reusing it", flush=True)
        else:
            port = local_redis_port(url)
            if port is None:
                raise SystemExit("Redis at REDIS_URL did not respond, and it is not a local server this script can start.")
            STATE.mkdir(exist_ok=True)
            server = run("Redis", find("redis-server"), "--port", str(port), "--bind", "127.0.0.1", "--save", "",
                         cwd=STATE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(50):
                if server.poll() is not None or redis_running(url):
                    break
                time.sleep(.1)
            if server.poll() is not None or not redis_running(url):
                raise SystemExit("Redis did not start.")
            print("Redis     started", flush=True)
        api = run("The API", sys.executable, "-m", "uvicorn", "inbound_desk.api:app", "--host", "127.0.0.1",
                  "--port", str(args.port), "--no-access-log", "--log-level", "warning")
        console = f"http://127.0.0.1:{args.port}/"
        wait_ready(console + "health/ready", api, "The API is not ready. Check DATABASE_URL, and run "
                   "'python -m inbound_desk.worker init-db' if the database has not been updated.")
        # Alerts link to this console unless .env names another address.
        os.environ.setdefault("CONSOLE_URL", console)
        # The worker starts last, so no lead is processed unless the rest is healthy.
        run("The worker", sys.executable, "-m", "inbound_desk.worker")
        print(f"\nConsole   {console}\nPassword  use CONSOLE_PASSWORD from .env\nSource    {lead_source()}"
              f"\nLive      {', '.join(live) or 'no providers enabled'}\n\nPress Ctrl+C to stop.", flush=True)
        if not args.no_browser:
            webbrowser.open(console)
        while True:
            for name, process in processes.items():
                if process.poll() is not None:
                    raise SystemExit(f"{name} stopped unexpectedly. Stopping the rest.")
            time.sleep(.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop(list(processes.values()))


if __name__ == "__main__":
    main()
