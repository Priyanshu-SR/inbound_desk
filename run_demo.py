"""Run the full synthetic demo without Docker or cloud services.

Needs initdb, pg_ctl and redis-server on PATH or under .venv/integration. Starts a private
PostgreSQL and Redis on free loopback ports, loads demo history, and runs the API and worker.
Everything stays in .demo/ and stops with Ctrl+C.
"""
import argparse
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from secrets import token_hex

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".demo"
LOCAL = ROOT / ".venv" / "integration"


def find(name):
    found = shutil.which(name) or next((str(path) for path in LOCAL.rglob(name + ("*.exe" if os.name == "nt" else ""))
                                        if path.is_file()), None)
    if not found:
        raise SystemExit(f"{name} was not found. Install PostgreSQL and Redis.")
    return found


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_ready(url, process, failure="The API did not start."):
    for _ in range(100):
        if process.poll() is not None:
            break
        try:
            with urllib.request.urlopen(url, timeout=2):
                return
        except OSError:
            time.sleep(.2)
    raise SystemExit(failure)


def exit_cleanly_on_signals():
    # Closing the terminal or a plain terminate should clean up exactly like Ctrl+C.
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.default_int_handler)


def start(register, *command, **kwargs):
    """Start a service and record it. Ctrl+C waits until it is recorded, so it can never be left running."""
    interrupted = []
    names = [name for name in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, name)]
    previous = {name: signal.signal(getattr(signal, name), lambda *_: interrupted.append(True)) for name in names}
    try:
        process = subprocess.Popen(command, **{"cwd": ROOT, **kwargs})
        register(process)
    finally:
        for name, handler in previous.items():
            signal.signal(getattr(signal, name), handler)
    if interrupted:
        raise KeyboardInterrupt
    return process


def stop(processes):
    for process in reversed(processes):
        process.terminate()
    for process in processes:
        process.wait(10)


def console_password(settings):
    """Use the configured password when it is valid, otherwise generate one."""
    password = (settings.get("CONSOLE_PASSWORD") or "").strip()
    return (password, True) if len(password) >= 16 else (token_hex(8), False)


def load_history(env):
    os.environ.update(env)
    from inbound_desk.db import close_pools, migrate
    from inbound_desk.demo import seed_history
    migrate()
    print(f"Loaded {seed_history()} synthetic leads.", flush=True)
    close_pools()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    initdb, pg_ctl, redis_server = find("initdb"), find("pg_ctl"), find("redis-server")
    data, quiet = STATE / "postgres", {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    STATE.mkdir(exist_ok=True)
    if not (data / "PG_VERSION").exists():
        subprocess.run([initdb, "-D", str(data), "-U", "demo", "-A", "trust", "-E", "UTF8", "--locale=C"], check=True, **quiet)
    db_port, redis_port = free_port(), free_port()
    password, configured = console_password(dotenv_values(ROOT / ".env") | os.environ)
    # Only the console password comes from .env. The rest override it, so the demo cannot reach a
    # configured database or provider.
    env = os.environ | {
        "LEAD_SOURCE": "demo", "DATABASE_URL": f"postgresql://demo@127.0.0.1:{db_port}/postgres",
        "REDIS_URL": f"redis://127.0.0.1:{redis_port}/0", "APOLLO_ENABLED": "0", "HUBSPOT_ENABLED": "0",
        "WEBHOOK_SECRET": token_hex(32), "CONSOLE_PASSWORD": password,
    }
    exit_cleanly_on_signals()
    python, processes = [sys.executable, "-m"], []

    def run(*command, **kwargs):
        return start(processes.append, *command, env=env, **kwargs)

    subprocess.run([pg_ctl, "-D", str(data), "-l", str(STATE / "postgres.log"), "-w",
                    "-o", f"-p {db_port} -c listen_addresses=127.0.0.1", "start"], check=True, **quiet)
    try:
        run(redis_server, "--port", str(redis_port), "--bind", "127.0.0.1", "--save", "", cwd=STATE, **quiet)
        # Start both services at once. They wait or retry until the schema exists.
        api = run(*python, "uvicorn", "inbound_desk.api:app", "--host", "127.0.0.1", "--port", str(args.port),
                  "--no-access-log", "--log-level", "warning")
        run(*python, "inbound_desk.worker")
        load_history(env)
        url = f"http://127.0.0.1:{args.port}/"
        wait_ready(url + "health/ready", api)
        shown = "use CONSOLE_PASSWORD from .env" if configured else password
        print(f"\nConsole   {url}\nPassword  {shown}\n\nPress Ctrl+C to stop.", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        while all(process.poll() is None for process in processes):
            time.sleep(.5)
        print("A demo process stopped unexpectedly.")
    except KeyboardInterrupt:
        pass
    finally:
        stop(processes)
        subprocess.run([pg_ctl, "-D", str(data), "-m", "fast", "-w", "stop"], **quiet)


if __name__ == "__main__":
    main()
