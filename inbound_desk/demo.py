"""Synthetic demo data for LEAD_SOURCE=demo.

Every person and company is fictional and uses the reserved .example domain. History is sorted by the real
rules, then backdated. New demo leads go through the real queue and worker with the in-process services
below, so nothing here can reach Apollo, HubSpot, email or Slack.
"""
import argparse
import random
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb

from .alerts import ALERT_CATEGORIES
from .config import DEMO_SOURCE, is_demo
from .db import close_pools, database
from .providers import SELF_EMPLOYED, PermanentProviderError, TemporaryProviderError
from .sorting import DISQUALIFIED, JOB, NETWORKING, PROJECT, REVIEW

COMPANIES = {
    "northwind-labs.example": ("Northwind Labs", "Software Development", 140),
    "brightpath.example": ("Brightpath Analytics", "Computer Software", 85),
    "harborcloud.example": ("Harbor Cloud", "Information Technology", 320),
    "quillstack.example": ("Quillstack", "Software", 36),
    "meridian-systems.example": ("Meridian Systems", "Enterprise Software", 1150),
    "copperline.example": ("Copperline Logistics", "Logistics", 460),
    "lumen-health.example": ("Lumen Health", "Hospital & Health Care", 2600),
    "silverbirch.example": ("Silverbirch Finance", "Financial Services", 240),
    "atlas-robotics.example": ("Atlas Robotics", "Industrial Automation", 175),
    "juniper-field.example": ("Juniper Field", "Education", 130),
    "slowriver.example": ("Slowriver Systems", "Software", 260),
}
PERSONAL = "freemail.example"
WAITING = 4
PEOPLE = ["Maya Lindqvist", "Tomas Varga", "Kavya Raman", "Oliver Brandt", "Amara Osei", "Lucia Ferrante", "Noah Whitlock",
          "Hana Sato", "Felix Moreau", "Zainab Yusuf", "Erik Halvorsen", "Ines Carvalho", "Daniel Okafor", "Greta Nowak"]
MESSAGES = {
    JOB: ["We're hiring an automation engineer and your background looks like a strong match. Could we book an interview next week?",
          "I'm a recruiter working with a Berlin startup. The role is full-time and remote. Would you like to hear more?",
          "We have an open position for a backend engineer. Could you send your CV and notice period?",
          "Would you like to join our team as a founding engineer? We can talk about salary and equity."],
    PROJECT: ["We need a developer to connect our CRM to a new billing tool. What are your hourly rates?",
              "Are you available for a freelance project? Our budget is around 4,000 euros.",
              "Could you send a quote for an internal reporting dashboard?",
              "Looking for someone to automate our lead intake. Is this something you take on as a contractor?"],
    NETWORKING: ["I enjoyed your write-up on queues and retries. Would love to connect.",
                 "I'm a student moving into automation. Could I get your advice on where to start?",
                 "We run a small meetup for Python developers. Would you like to give a short talk?",
                 "I maintain an open-source workflow library and would like to collaborate."],
    REVIEW: ["Hello, can you get back to me when you have a moment?",
             "We offer SEO packages that put your site on the first page of Google.",
             "We have a full-time role, but we could also start with a freelance project. Which do you prefer?",
             "Following up on our conversation at the conference."],
}


def person(name, domain, message, company=None):
    return {"name": name, "email": f"{name.split()[0].lower()}@{domain}", "message": message,
            "company": company or COMPANIES[domain][0]}


# Cycled by the console's "Send test lead" button so each click shows a different path.
SCENARIOS = [
    person("Maya Lindqvist", "northwind-labs.example", MESSAGES[JOB][0]),
    person("Tomas Varga", PERSONAL, MESSAGES[PROJECT][1], "Self employed"),
    person("Amara Osei", "copperline.example", MESSAGES[REVIEW][2]),
    person("Felix Moreau", "slowriver.example", MESSAGES[NETWORKING][0]),
    person("Greta Nowak", PERSONAL, MESSAGES[REVIEW][1], "Nowak Marketing"),
    person("Rejected Example", PERSONAL, MESSAGES[NETWORKING][3], "Contact HubSpot refuses"),
]


class SyntheticAlerts:
    def send(self, job_id, lead, decision):
        return {"channel": "email", "failed": [], "simulated": True}


class SyntheticProviders:
    """Stands in for Apollo, HubSpot and the alerts, including HubSpot's failures."""
    simulated = True
    hubspot_token = "simulated"

    def __init__(self):
        self.slow_calls = 0
        self.alerts = SyntheticAlerts()

    def company_domain(self, lead):
        domain = lead.email.rpartition("@")[2]
        if SELF_EMPLOYED.fullmatch(lead.company):
            return None, "self_employed"
        return (None, "personal_email") if domain == PERSONAL else (domain, None)

    def enrich_company(self, domain):
        company = COMPANIES.get(domain)
        return dict(zip(("name", "industry", "employees"), company)) if company else None

    def save_contact(self, lead, category):
        if lead.email.startswith("rejected@"):
            raise PermanentProviderError(code="hubspot_rejected")
        if lead.email.endswith("@slowriver.example"):
            self.slow_calls += 1
            if self.slow_calls % 2:
                raise TemporaryProviderError(code="hubspot_rate_limited")
        return simulated_id(lead.email)


def simulated_id(email):
    return str(900000 + sum(ord(character) * place for place, character in enumerate(email, 1)))


def scenario(number):
    return SCENARIOS[number % len(SCENARIOS)]


def history(days=30, seed=7):
    """Yield backdated leads from oldest to newest, quieter at weekends."""
    rng = random.Random(seed)
    now = datetime.now(timezone.utc)
    domains = [domain for domain in COMPANIES if domain != "slowriver.example"]
    count = 0
    for age in range(days * 2, 0, -1):
        day = now - timedelta(days=age)
        base = 1 if day.weekday() >= 5 else 3
        for _ in range(rng.randint(base - 1, base + (2 if age <= days else 1))):
            received = day.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
                seconds=int(rng.triangular(6 * 3600, 21 * 3600, 13 * 3600)))
            kind = rng.choices((JOB, PROJECT, NETWORKING, REVIEW), (30, 28, 24, 18))[0]
            message = rng.choice(MESSAGES[kind])
            count += 1
            failed = count % 45 == 0
            if failed:
                lead = dict(SCENARIOS[-1], message=message)
            elif rng.random() < .35:
                lead = person(rng.choice(PEOPLE), PERSONAL, message, "Self employed")
            else:
                lead = person(rng.choice(PEOPLE), rng.choice(domains), message)
            yield received, lead, failed, rng.uniform(1.2, 4.5), rng


def seed_history():
    from .models import Lead
    from .worker import decide
    providers = SyntheticProviders()
    with database() as conn:
        # A running worker would otherwise add history between the two deletes.
        conn.execute("LOCK TABLE inbound.jobs IN SHARE ROW EXCLUSIVE MODE")
        conn.execute("DELETE FROM inbound.audit a USING inbound.jobs j WHERE a.job_id=j.job_id AND j.source=%s",
                     (DEMO_SOURCE,))
        conn.execute("DELETE FROM inbound.jobs WHERE source=%s", (DEMO_SOURCE,))
        jobs, audit, leads = [], [], []
        for index, (received, details, *rest) in enumerate(history(), 1):
            lead = Lead(event_id=f"history-{index}", **details)
            leads.append((lead, decide(lead, providers), received, *rest))
        # The newest unclear leads are still waiting, so the Review page always has something to show.
        unclear = [lead.event_id for lead, decision, _, failed, *_ in leads
                   if decision["category"] == REVIEW and not failed]
        waiting = set(unclear[-WAITING:])
        for lead, decision, received, failed, seconds, rng in leads:
            job_id = uuid4()
            decided = received + timedelta(seconds=seconds)
            done = decided + timedelta(seconds=.6)
            error = "hubspot_rejected" if failed else None
            states = [("queued", received, "engine", None),
                      ("processing", received + timedelta(seconds=seconds / 2), "engine", None)]
            alert = None
            if decision["category"] in ALERT_CATEGORIES:
                alert = providers.alerts.send(job_id, lead, decision)
                states.append(("alerted", decided, "engine", alert["channel"]))
            states.append(("failed" if failed else "completed", done, "engine", error))
            review = None
            if decision["category"] == REVIEW and not failed and lead.event_id not in waiting:
                category = (DISQUALIFIED if decision["reason_code"] == "possible_pitch"
                            else rng.choice((JOB, PROJECT, NETWORKING, DISQUALIFIED)))
                at = done + timedelta(minutes=rng.randint(12, 400))
                review = {"category": category, "from": REVIEW, "note": "", "at": at.isoformat()}
                states += [("reviewed", at, "owner", category), ("queued", at, "owner", "sync_review"),
                           ("processing", at + timedelta(seconds=1), "engine", None),
                           ("completed", at + timedelta(seconds=2), "engine", None)]
            attempts = 2 if review else 1
            hubspot = None if failed else {"contact_id": simulated_id(lead.email), "simulated": True}
            jobs.append((job_id, DEMO_SOURCE, lead.event_id, Jsonb(lead.model_dump()), "failed" if failed else "completed",
                         attempts, attempts + 2, Jsonb(decision), Jsonb(review) if review else None,
                         Jsonb(hubspot) if hubspot else None, Jsonb(alert) if alert else None, error, received, decided))
            audit += [(job_id, state, at, actor, detail) for state, at, actor, detail in states]
        with conn.cursor() as cursor:
            cursor.executemany("""INSERT INTO inbound.jobs(job_id,source,event_id,payload,status,attempt_count,
                attempt_limit,decision,review,hubspot,alert,error_code,received_at,decided_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", jobs)
            cursor.executemany("""INSERT INTO inbound.audit(job_id,state,recorded_at,actor,detail)
                VALUES (%s,%s,%s,%s,%s)""", audit)
    return len(jobs)


def main():
    argparse.ArgumentParser(description="Replace the demo source with fresh synthetic history.").parse_args()
    if not is_demo():
        raise SystemExit("Set LEAD_SOURCE=demo. Other sources are never modified.")
    print(f"Loaded {seed_history()} synthetic leads into the demo source.")
    close_pools()


if __name__ == "__main__":
    main()
