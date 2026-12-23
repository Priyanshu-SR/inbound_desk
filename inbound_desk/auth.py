"""One password for the console, and one secret for the website's signed requests.

Signing in swaps the password for a signed, HttpOnly cookie, so page scripts never hold a credential.
Scripts can send the password as a bearer token instead.
"""
import hashlib
import hmac
import os
import time
from collections import deque

from fastapi import HTTPException, Request

SESSION_COOKIE = "inbound_session"
SESSION_SECONDS = 8 * 60 * 60
CSRF_HEADER = "x-console-request"
MIN_PASSWORD = 16
MIN_SECRET = 32
MAX_FAILURES = 10
FAILURE_WINDOW = 60
_failures = deque()


def validate_secrets():
    password, secret = (os.getenv(name, "").strip() for name in ("CONSOLE_PASSWORD", "WEBHOOK_SECRET"))
    if len(password) < MIN_PASSWORD or len(secret) < MIN_SECRET or password == secret:
        raise RuntimeError(f"Set CONSOLE_PASSWORD (at least {MIN_PASSWORD} characters) and a different "
                           f"WEBHOOK_SECRET (at least {MIN_SECRET} characters).")


def correct_password(value):
    """Check the password, allowing only a few wrong guesses a minute."""
    now = time.monotonic()
    while _failures and _failures[0] < now - FAILURE_WINDOW:
        _failures.popleft()
    if len(_failures) >= MAX_FAILURES:
        raise HTTPException(429, "too_many_attempts", headers={"Retry-After": str(FAILURE_WINDOW)})
    expected = os.getenv("CONSOLE_PASSWORD", "").strip()
    if expected and hmac.compare_digest(value.strip().encode(), expected.encode()):
        return True
    _failures.append(now)
    return False


def _sign(payload):
    # Deriving the key from both secrets means changing either one ends every session.
    material = "\0".join(os.getenv(name, "") for name in ("WEBHOOK_SECRET", "CONSOLE_PASSWORD"))
    key = hashlib.sha256(b"inbound-session-v2\0" + material.encode()).digest()
    return hmac.digest(key, payload.encode(), "sha256").hex()


def issue_session():
    expires = str(int(time.time()) + SESSION_SECONDS)
    return f"{expires}.{_sign(expires)}"


def valid_session(cookie):
    expires, _, signature = cookie.partition(".")
    return hmac.compare_digest(_sign(expires).encode(), signature.encode()) and int(expires) > time.time()


def require_sign_in(request: Request):
    header = request.headers.get("authorization", "")
    if header:
        allowed = header.startswith("Bearer ") and correct_password(header[7:])
    else:
        allowed = valid_session(request.cookies.get(SESSION_COOKIE, ""))
        # A custom header cannot be sent cross-site without CORS approval, which this API never gives.
        if allowed and request.method not in ("GET", "HEAD") and CSRF_HEADER not in request.headers:
            raise HTTPException(403, "missing_console_header")
    if not allowed:
        raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
