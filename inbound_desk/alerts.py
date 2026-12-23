"""Tell me about leads that matter: email first, Slack only if the email fails."""
import os
import re

import httpx

from .sorting import JOB, PROJECT, REVIEW

RESEND_URL = "https://api.resend.com/emails"
SLACK_URL = re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]+")
ALERT_CATEGORIES = (JOB, PROJECT, REVIEW)
# Resend's shared sender. It can only reach the Resend account's own address, which is all this needs.
DEFAULT_SENDER = "Inbound Desk <onboarding@resend.dev>"


def summary(lead, decision, link):
    company = decision["company"] or {}
    size = f"{company['employees']:,} employees" if company.get("employees") else None
    facts = ", ".join(filter(None, (company.get("name"), company.get("industry"), size)))
    title = f"{decision['category']}: {lead.name} ({lead.company})"
    lines = [f"From: {lead.name} <{lead.email}>", f"Company: {lead.company}"]
    lines += [f"Apollo: {facts}"] if facts else []
    lines += ["", lead.message]
    return title, "\n".join(lines + (["", f"Open in Inbound Desk: {link}"] if link else []))


class Alerts:
    simulated = False

    def __init__(self, client, *, resend_key=None, email=None, sender=DEFAULT_SENDER, slack_url=None, console_url=None):
        self.client = client
        self.resend_key = resend_key
        self.email = email
        self.sender = sender
        self.slack_url = slack_url
        self.console_url = console_url

    @classmethod
    def from_environment(cls, client):
        """Return None when neither channel is set up."""
        key, email, slack_url, sender, console_url = (os.getenv(name, "").strip() for name in (
            "RESEND_API_KEY", "ALERT_EMAIL", "SLACK_WEBHOOK_URL", "ALERT_FROM", "CONSOLE_URL"))
        # Render publishes the address of a hosted service itself.
        console_url = console_url or os.getenv("RENDER_EXTERNAL_URL", "").strip()
        if bool(key) != bool(email):
            raise RuntimeError("Set both RESEND_API_KEY and ALERT_EMAIL, or neither.")
        if key and (not key.isascii() or not key.isprintable() or " " in key):
            raise RuntimeError("RESEND_API_KEY is not a valid key.")
        if slack_url and not SLACK_URL.fullmatch(slack_url):
            raise RuntimeError("SLACK_WEBHOOK_URL must be a link that starts with https://hooks.slack.com/services/")
        if not key and not slack_url:
            return None
        return cls(client, resend_key=key, email=email, sender=sender or DEFAULT_SENDER, slack_url=slack_url,
                   console_url=console_url.rstrip("/"))

    @property
    def channels(self):
        return [name for name, ready in (("email", self.resend_key), ("slack", self.slack_url)) if ready]

    def send(self, job_id, lead, decision):
        """Try each channel in order. Never raises, because a lost alert must not hold up a lead."""
        title, text = summary(lead, decision, f"{self.console_url}/#/leads?job={job_id}" if self.console_url else None)
        failed = []
        for channel in self.channels:
            error = self.send_email(job_id, lead, title, text) if channel == "email" else self.send_slack(title, text)
            if not error:
                return {"channel": channel, "failed": failed}
            failed.append(error)
        return {"channel": None, "failed": failed}

    def send_email(self, job_id, lead, title, text):
        # Replying in the inbox answers the person. The key stops a retried job from emailing twice.
        return self.post("email", RESEND_URL, headers={"Authorization": f"Bearer {self.resend_key}",
                                                       "Idempotency-Key": f"lead-{job_id}"},
                         json={"from": self.sender, "to": [self.email], "reply_to": lead.email, "subject": title,
                               "text": text})

    def send_slack(self, title, text):
        # Escaping these three characters stops a message from creating links or notifying a whole channel.
        safe = f"{title}\n{text}".replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return self.post("slack", self.slack_url, json={"text": safe, "mrkdwn": False, "unfurl_links": False,
                                                        "unfurl_media": False})

    def post(self, channel, url, **request):
        # Return only a code. Error text could contain the lead or the secret Slack link.
        try:
            status = self.client.post(url, **request).status_code
        except httpx.HTTPError:
            return f"{channel}_unreachable"
        return None if 200 <= status < 300 else f"{channel}_status_{status}"
