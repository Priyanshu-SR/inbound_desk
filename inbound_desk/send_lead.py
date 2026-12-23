"""Send one signed test lead to a running API, exactly as the website will."""
import argparse
import hmac
import json
import os
import time
from uuid import uuid4

import httpx

from .config import lead_source, validate_source
from .models import Lead


def send_lead(client, payload, source, secret):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    stamp = str(int(time.time()))
    signature = hmac.digest(secret.encode(), stamp.encode() + b"." + body, "sha256").hex()
    return client.post(f"/v1/sources/{source}/leads", content=body, headers={
        "Content-Type": "application/json", "X-Timestamp": stamp, "X-Signature": signature,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--company", default="Self employed")
    parser.add_argument("--message", required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    validate_source()
    secret = os.getenv("WEBHOOK_SECRET")
    if not secret:
        parser.error("Set WEBHOOK_SECRET.")
    lead = Lead(event_id=uuid4().hex, name=args.name, email=args.email, company=args.company, message=args.message)
    with httpx.Client(base_url=args.url, timeout=12) as client:
        response = send_lead(client, lead.model_dump(), lead_source(), secret)
        response.raise_for_status()
    print(f"Lead accepted. Open {args.url}/#/leads?job={response.json()['job_id']}")


if __name__ == "__main__":
    main()
