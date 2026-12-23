"""Environment settings shared by the API, worker and command-line tools."""
import os
import re
from pathlib import Path

from dotenv import load_dotenv

PACKAGE = Path(__file__).resolve().parent
load_dotenv(PACKAGE.parent / ".env")
DEFAULT_SOURCE = "website"
DEMO_SOURCE = "demo"


def lead_source():
    return os.getenv("LEAD_SOURCE") or DEFAULT_SOURCE


def is_demo(source=None):
    """The demo source uses synthetic data and can never reach a live provider."""
    return (source or lead_source()) == DEMO_SOURCE


def validate_source():
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", lead_source()):
        raise RuntimeError("LEAD_SOURCE must be a lowercase source slug.")


def enabled(flag):
    value = os.getenv(flag) or "0"
    if value not in {"0", "1"}:
        raise RuntimeError(f"{flag} must be 0 or 1.")
    return value == "1"


def provider_token(flag, variable):
    if not enabled(flag):
        return None
    token = os.getenv(variable, "").strip()
    if not token or any(not character.isascii() or not character.isprintable() or character.isspace()
                        for character in token):
        raise RuntimeError(f"{variable} must contain a valid token when {flag} is enabled.")
    return token
