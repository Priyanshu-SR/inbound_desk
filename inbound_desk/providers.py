"""Live services: Apollo company lookup and HubSpot contacts, plus my alerts."""
import json
import os
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx

from .alerts import Alerts
from .config import provider_token

APOLLO_ENRICH_URL = "https://api.apollo.io/api/v1/organizations/enrich"
HUBSPOT_CONTACTS_URL = "https://api.hubapi.com/crm/objects/2026-09/contacts"
# The only custom field. HubSpot provides the others.
HUBSPOT_CATEGORY_PROPERTY = "inbound_desk_category"
DEFAULT_APOLLO_CREDIT_BUDGET = 10
MAX_APOLLO_CREDIT_BUDGET = 30
MAX_RESPONSE_BYTES = 512 * 1024
MAX_RETRY_AFTER = 24 * 60 * 60
RESERVED_SUFFIXES = (".example", ".test", ".invalid", ".localhost", ".local", ".internal", ".onion",
                     ".home.arpa", ".example.com", ".example.net", ".example.org")
PERSONAL_EMAIL = re.compile(
    r"(?:gmail|googlemail|yahoo|ymail|hotmail|outlook|live|msn|icloud|gmx|yandex|rediffmail|protonmail|zohomail|fastmail|tutanota)"
    r"\.[a-z]{2,3}(?:\.[a-z]{2})?|(?:me|mac|aol|mail|hey|qq|163|126)\.com|(?:proton|pm)\.me|web\.de|tuta\.io")
SELF_EMPLOYED = re.compile(r"(?:self[- ]?employed|freelancer?|independent|none|n/?a|-)", re.I)


class ProviderError(Exception):
    def __init__(self, *args, code=None, retry_after=0):
        super().__init__(*args)
        self.code = code
        self.retry_after = retry_after


class TemporaryProviderError(ProviderError):
    """A provider call may succeed on another attempt."""


class PermanentProviderError(ProviderError):
    """Retrying the provider call would not help."""


def company_domain(lead):
    """The website worth looking up, or None and why there is nothing to look up."""
    domain = lead.email.rpartition("@")[2].removeprefix("www.")
    if SELF_EMPLOYED.fullmatch(lead.company):
        return None, "self_employed"
    if PERSONAL_EMAIL.fullmatch(domain):
        return None, "personal_email"
    if domain.endswith(RESERVED_SUFFIXES) or domain in {"example.com", "example.net", "example.org"}:
        return None, "not_found"
    return domain, None


def retry_after(value):
    if value is None:
        return 0
    value = value.strip()
    if value.isascii() and value.isdigit():
        # Avoid int()'s input-length limit and cap long provider delays.
        return min(MAX_RETRY_AFTER, int(value.lstrip("0")[:6] or "0"))
    try:
        deadline = parsedate_to_datetime(value)
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        seconds = (deadline - datetime.now(timezone.utc)).total_seconds()
        return min(MAX_RETRY_AFTER, max(0, int(seconds + 1)))
    except (TypeError, ValueError, OverflowError):
        return 0


class Providers:
    simulated = False

    def __init__(self, client, *, apollo_key=None, hubspot_token=None, apollo_budget=DEFAULT_APOLLO_CREDIT_BUDGET,
                 alerts=None):
        self.client = client
        self.apollo_key = apollo_key
        self.hubspot_token = hubspot_token
        self.apollo_budget = apollo_budget
        self.alerts = alerts

    @classmethod
    def from_environment(cls, client):
        apollo_key = provider_token("APOLLO_ENABLED", "APOLLO_API_KEY")
        budget = os.getenv("APOLLO_CREDIT_BUDGET", str(DEFAULT_APOLLO_CREDIT_BUDGET))
        if apollo_key and not (budget.isascii() and budget.isdigit() and len(budget) <= 2
                               and int(budget) <= MAX_APOLLO_CREDIT_BUDGET):
            raise RuntimeError(f"APOLLO_CREDIT_BUDGET must be a whole number from 0 to {MAX_APOLLO_CREDIT_BUDGET}.")
        return cls(client, apollo_key=apollo_key, apollo_budget=int(budget) if apollo_key else 0,
                   hubspot_token=provider_token("HUBSPOT_ENABLED", "HUBSPOT_ACCESS_TOKEN"),
                   alerts=Alerts.from_environment(client))

    def company_domain(self, lead):
        return company_domain(lead)

    def fetch(self, provider, method, url, *, retry_statuses=(), allow_missing=False, **kwargs):
        invalid = f"{provider}_invalid_response"
        try:
            with self.client.stream(method, url, **kwargs) as response:
                status = response.status_code
                if status == 404 and allow_missing:
                    return None
                if status in (408, 429, *retry_statuses) or 500 <= status < 600:
                    raise TemporaryProviderError(code=f"{provider}_retries_exhausted",
                                                 retry_after=retry_after(response.headers.get("Retry-After")))
                if status in {401, 403}:
                    raise PermanentProviderError(code=f"{provider}_access_denied")
                if not response.is_success:
                    raise PermanentProviderError(code=f"{provider}_rejected")
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=8192):
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise PermanentProviderError(code=invalid)
                    body.extend(chunk)
        except httpx.TransportError:
            raise TemporaryProviderError(code=f"{provider}_retries_exhausted") from None
        except httpx.DecodingError:
            raise PermanentProviderError(code=invalid) from None
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise PermanentProviderError(code=invalid) from None
        if not isinstance(data, dict):
            raise PermanentProviderError(code=invalid)
        return data

    def enrich_company(self, domain):
        data = self.fetch("apollo", "GET", APOLLO_ENRICH_URL, allow_missing=True,
                          params={"domain": domain}, headers={"X-Api-Key": self.apollo_key})
        if data is None:
            return None
        if "organization" not in data:
            raise PermanentProviderError(code="apollo_invalid_response")
        organization = data["organization"]
        if organization is None:
            return None
        if not isinstance(organization, dict):
            raise PermanentProviderError(code="apollo_invalid_response")
        matched_domain = organization.get("primary_domain")
        if not isinstance(matched_domain, str) or matched_domain.lower().removeprefix("www.") != domain:
            return None
        profile = {}
        for field, maximum in (("name", 200), ("industry", 100)):
            value = organization.get(field)
            if isinstance(value, str) and 1 <= len(value.strip()) <= maximum and value.strip().isprintable():
                profile[field] = value.strip()
        employees = organization.get("estimated_num_employees")
        if type(employees) is int and 1 <= employees <= 100_000_000:
            profile["employees"] = employees
        return profile or None

    def hubspot_request(self, method, path="", **kwargs):
        # A 409 means another request just created the contact, so the next attempt updates it.
        return self.fetch("hubspot", method, HUBSPOT_CONTACTS_URL + path, retry_statuses=(409, 423, 477),
                          headers={"Authorization": f"Bearer {self.hubspot_token}"}, **kwargs)

    def save_contact(self, lead, category):
        """Create the contact, or update its latest message and category.

        Anyone can type someone else's email into a public form, so an existing name and company stay as they are.
        """
        latest = {"message": lead.message, HUBSPOT_CATEGORY_PROPERTY: category}
        saved = self.hubspot_request("PATCH", "/" + quote(lead.email, safe=""), params={"idProperty": "email"},
                                     json={"properties": latest}, allow_missing=True)
        if saved is None:
            first, _, last = lead.name.partition(" ")
            saved = self.hubspot_request("POST", json={"properties": {
                "email": lead.email, "firstname": first, "lastname": last.strip(), "company": lead.company, **latest}})
        contact_id = saved.get("id")
        if not isinstance(contact_id, str) or not re.fullmatch(r"[0-9]{1,32}", contact_id):
            raise PermanentProviderError(code="hubspot_invalid_response")
        return contact_id
