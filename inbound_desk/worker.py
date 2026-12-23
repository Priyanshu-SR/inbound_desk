"""Queue worker. PostgreSQL owns job state and Redis only carries wake-up notifications."""
import logging
import os
import signal
import sys
import time
from contextlib import contextmanager
from threading import Event, Thread
from uuid import UUID, uuid4

import httpx
import psycopg
import redis
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from .alerts import ALERT_CATEGORIES
from .config import DEFAULT_SOURCE, is_demo, lead_source, validate_source
from .db import close_pools, database, migrate
from .demo import SyntheticProviders
from .models import Lead
from .providers import PermanentProviderError, ProviderError, Providers, TemporaryProviderError
from .sorting import sort_message

QUEUE = "inbound:v1:ready"
MAX_ATTEMPTS = 3
LEASE_SECONDS = 60
RETRY_BASE_SECONDS = 5
HEARTBEAT_SECONDS = 30
IDLE_SECONDS = 5
APOLLO_RESERVATION_SECONDS = 30
APOLLO_PROFILE_CACHE_DAYS = 30
APOLLO_MISS_CACHE_DAYS = 7
logger = logging.getLogger(__name__)


def queue_name(source):
    return QUEUE if source == DEFAULT_SOURCE else f"{QUEUE}:{source}"


def dispatch(client, source=DEFAULT_SOURCE):
    # The queued job doubles as an outbox. Reoffer it if the notification is lost.
    # attempt_count never resets, so backoff counts attempts within the current allowance.
    with database() as conn:
        conn.execute("""WITH due AS (
            SELECT job_id, status AS previous_status FROM inbound.jobs
            WHERE source=%s AND ((status='processing' AND lease_until <= now())
               OR (status='retry_wait' AND next_dispatch <= now()))
            ORDER BY COALESCE(lease_until, next_dispatch), job_id
            LIMIT 32 FOR UPDATE SKIP LOCKED
        ), recovered AS (
            UPDATE inbound.jobs j SET
                status=CASE
                    WHEN due.previous_status='retry_wait' THEN 'queued'
                    WHEN j.attempt_count >= j.attempt_limit THEN 'failed'
                    ELSE 'retry_wait' END,
                error_code=CASE WHEN due.previous_status='processing' AND j.attempt_count >= j.attempt_limit
                    THEN 'lease_expired' END,
                lease_until=NULL,
                next_dispatch=now() + CASE WHEN due.previous_status='processing'
                    THEN %s * power(2, greatest(j.attempt_count - j.attempt_limit + %s - 1, 0)) * interval '1 second'
                    ELSE interval '0 seconds' END
            FROM due WHERE j.job_id=due.job_id RETURNING j.job_id, j.status, j.error_code
        )
        INSERT INTO inbound.audit(job_id,state,detail) SELECT job_id,status,error_code FROM recovered""",
                     (source, RETRY_BASE_SECONDS, MAX_ATTEMPTS))
        jobs = conn.execute("""WITH due AS (
            SELECT job_id FROM inbound.jobs WHERE source=%s AND status='queued' AND next_dispatch <= now()
            ORDER BY next_dispatch LIMIT 32 FOR UPDATE SKIP LOCKED)
            UPDATE inbound.jobs j SET next_dispatch=now()+interval '15 seconds'
            FROM due WHERE j.job_id=due.job_id RETURNING j.job_id""", (source,)).fetchall()
    if jobs:
        client.rpush(queue_name(source), *(str(job["job_id"]) for job in jobs))


def claim(job_id, source=DEFAULT_SOURCE):
    with database() as conn:
        job = conn.execute("""UPDATE inbound.jobs SET status='processing',
            attempt_count=attempt_count+1, lease_until=now()+%s*interval '1 second'
            WHERE job_id=%s AND source=%s AND status='queued'
            RETURNING payload,attempt_count,attempt_limit,decision,review,alert""",
            (LEASE_SECONDS, job_id, source)).fetchone()
        if job:
            conn.execute("INSERT INTO inbound.audit(job_id,state) VALUES (%s,'processing')", (job_id,))
        return job


def save_decision(job_id, attempt, decision):
    with database() as conn:
        updated = conn.execute("""UPDATE inbound.jobs SET decision=%s, decided_at=COALESCE(decided_at, now())
            WHERE job_id=%s AND status='processing' AND attempt_count=%s AND lease_until>clock_timestamp()""",
            (Jsonb(decision), job_id, attempt))
    return bool(updated.rowcount)


def apollo_company(providers, domain):
    """Return the company, if any, and what happened to the lookup."""
    # Serialize reservations per domain, then release the transaction before calling Apollo.
    with database() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(21440, hashtext(%s))", (domain,))
        cached = conn.execute("""SELECT profile, expires_at > now() AS fresh,
            ceil(extract(epoch FROM reserved_until - now())) AS seconds_remaining
            FROM inbound.apollo_company_cache WHERE domain=%s FOR UPDATE""", (domain,)).fetchone()
        if cached and cached["fresh"]:
            return cached["profile"], "found" if cached["profile"] else "not_found"
        if cached and (cached["seconds_remaining"] or 0) > 0:
            raise TemporaryProviderError(code="apollo_lookup_in_progress", retry_after=int(cached["seconds_remaining"]))
        slot = conn.execute("""UPDATE inbound.apollo_budget SET requests=requests+1
            WHERE singleton AND requests<%s RETURNING requests""", (providers.apollo_budget,)).fetchone()
        if not slot:
            return None, "budget_used"
        reservation = slot["requests"]
        conn.execute("""INSERT INTO inbound.apollo_company_cache(domain,reservation,reserved_until)
            VALUES (%s,%s,now()+%s*interval '1 second') ON CONFLICT(domain) DO UPDATE SET
            reservation=excluded.reservation, reserved_until=excluded.reserved_until""",
            (domain, reservation, APOLLO_RESERVATION_SECONDS))
    try:
        company = providers.enrich_company(domain)
    except ProviderError:
        with database() as conn:
            conn.execute("UPDATE inbound.apollo_company_cache SET reserved_until=NULL WHERE domain=%s AND reservation=%s",
                         (domain, reservation))
        raise
    with database() as conn:
        conn.execute("""UPDATE inbound.apollo_company_cache SET profile=%s,
            expires_at=now()+%s*interval '1 day', reserved_until=NULL WHERE domain=%s AND reservation=%s""",
            (Jsonb(company) if company is not None else None,
             APOLLO_PROFILE_CACHE_DAYS if company else APOLLO_MISS_CACHE_DAYS, domain, reservation))
    return company, "found" if company else "not_found"


def look_up_company(lead, providers):
    """Company details are a bonus, so no lookup problem may delay or fail a lead."""
    if not providers or not (providers.simulated or providers.apollo_key):
        return None, "off"
    domain, reason = providers.company_domain(lead)
    if not domain:
        return None, reason
    try:
        if providers.simulated:
            company = providers.enrich_company(domain)
            return company, "found" if company else "not_found"
        return apollo_company(providers, domain)
    except ProviderError as exc:
        logger.warning("company_lookup_failed code=%s", exc.code)
        return None, "unavailable"


def decide(lead, providers):
    company, lookup = look_up_company(lead, providers)
    return {**sort_message(lead.message), "company": company, "lookup": lookup}


def send_alert(job_id, attempt, job, lead, decision, providers):
    """Alert once per lead. An alert that failed is tried again only if the lead is processed again."""
    if (not providers or not providers.alerts or decision["category"] not in ALERT_CATEGORIES
            or job["review"] or (job["alert"] or {}).get("channel")):
        return
    alert = providers.alerts.send(job_id, lead, decision)
    if alert["failed"]:
        logger.warning("alert_failed job_id=%s codes=%s", job_id, ",".join(alert["failed"]))
    with database() as conn:
        updated = conn.execute("""UPDATE inbound.jobs SET alert=%s WHERE job_id=%s AND status='processing'
            AND attempt_count=%s""", (Jsonb(alert), job_id, attempt))
        if updated.rowcount:
            conn.execute("INSERT INTO inbound.audit(job_id,state,detail) VALUES (%s,%s,%s)",
                         (job_id, "alerted" if alert["channel"] else "alert_failed", alert["channel"]))


def finish(job_id, attempt, status, *, hubspot=None, error_code=None, delay=0, detail=None):
    # The attempt number fences off any worker whose lease has expired.
    with database() as conn:
        updated = conn.execute("""UPDATE inbound.jobs SET status=%s, hubspot=COALESCE(%s, hubspot),
            error_code=%s, lease_until=NULL, next_dispatch=now()+%s*interval '1 second'
            WHERE job_id=%s AND status='processing' AND attempt_count=%s AND lease_until>clock_timestamp()""",
            (status, Jsonb(hubspot) if hubspot else None, error_code, delay, job_id, attempt))
        if updated.rowcount:
            conn.execute("INSERT INTO inbound.audit(job_id,state,detail) VALUES (%s,%s,%s)",
                         (job_id, status, error_code or detail))
    if updated.rowcount and error_code:
        logger.warning("worker_job_failed job_id=%s attempt=%d code=%s", job_id, attempt, error_code)


def process(job_id, source=DEFAULT_SOURCE, providers=None):
    job = claim(job_id, source)
    if not job:
        return
    attempt = job["attempt_count"]

    def retry(code, retry_after=0):
        if attempt >= job["attempt_limit"]:
            finish(job_id, attempt, "failed", error_code=code)
        else:
            cycle = max(0, attempt - job["attempt_limit"] + MAX_ATTEMPTS - 1)
            finish(job_id, attempt, "retry_wait", delay=max(retry_after, RETRY_BASE_SECONDS * 2 ** cycle), detail=code)

    try:
        lead = Lead.model_validate(job["payload"])
        decision, hubspot = job["decision"], None
        if decision is None:
            decision = decide(lead, providers)
            if not save_decision(job_id, attempt, decision):
                return
        # Before HubSpot, so its problems never delay the alert.
        send_alert(job_id, attempt, job, lead, decision, providers)
        if providers and providers.hubspot_token:
            # HubSpot gets my category when I have set one. The rules' decision stays unchanged.
            category = (job["review"] or decision)["category"]
            hubspot = {"contact_id": providers.save_contact(lead, category), "simulated": providers.simulated}
    except TemporaryProviderError as exc:
        retry(exc.code or "provider_retries_exhausted", exc.retry_after)
    except PermanentProviderError as exc:
        finish(job_id, attempt, "failed", error_code=exc.code or "provider_rejected")
    except ValidationError:
        finish(job_id, attempt, "failed", error_code="invalid_job_payload")
    except psycopg.Error:
        # Storage trouble belongs to the main loop. The lease returns the job.
        raise
    except Exception as exc:
        # One bad job must not take the worker down. Log the type only, since text may hold lead data.
        logger.error("worker_unexpected_error job_id=%s type=%s", job_id, type(exc).__name__)
        retry("internal_error")
    else:
        finish(job_id, attempt, "completed", hubspot=hubspot)


def tick(client, source=DEFAULT_SOURCE, providers=None, wait=1):
    dispatch(client, source)
    message = client.blpop(queue_name(source), timeout=wait)
    if message:
        try:
            job_id = UUID(message[1].decode())
        except ValueError:
            return
        process(job_id, source, providers)


def heartbeat(source, worker_id, integrations):
    with database() as conn:
        conn.execute("""INSERT INTO inbound.workers(source,worker_id,integrations) VALUES (%s,%s,%s)
            ON CONFLICT (source,worker_id) DO UPDATE SET last_seen=now(), integrations=excluded.integrations""",
                     (source, worker_id, Jsonb(integrations)))
        conn.execute("DELETE FROM inbound.workers WHERE source=%s AND last_seen < now()-interval '1 day'", (source,))


def integrations_for(providers):
    if providers.simulated:
        return {"lookup": "simulated", "crm": "simulated", "alerts": ["simulated"]}
    return {"lookup": "apollo" if providers.apollo_key else "off", "crm": "hubspot" if providers.hubspot_token else "off",
            "alerts": providers.alerts.channels if providers.alerts else []}


def run(stop):
    """Process leads until stop is set."""
    source, worker_id = lead_source(), uuid4()
    # Each check costs a database query, so a quiet live inbox is checked less often than the demo.
    wait = 1 if is_demo(source) else IDLE_SECONDS
    with (redis.Redis.from_url(os.environ["REDIS_URL"], socket_timeout=wait + 3, socket_connect_timeout=3) as client,
          httpx.Client(timeout=httpx.Timeout(8, connect=3), trust_env=False) as http):
        providers = SyntheticProviders() if is_demo(source) else Providers.from_environment(http)
        integrations = integrations_for(providers)
        logger.info("worker_started source=%s integrations=%s", source, integrations)
        delay, beat_at = 2, 0
        while not stop.is_set():
            try:
                if time.monotonic() >= beat_at:
                    heartbeat(source, worker_id, integrations)
                    beat_at = time.monotonic() + HEARTBEAT_SECONDS
                tick(client, source, providers, wait)
                delay = 2
            except (redis.RedisError, psycopg.Error):
                logger.warning("worker_storage_or_queue_unavailable retry_in_seconds=%d", delay)
                stop.wait(delay)
                delay = min(30, delay * 2)


def prepare():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    validate_source()
    if not os.getenv("DATABASE_URL") or not os.getenv("REDIS_URL"):
        raise SystemExit("The worker requires DATABASE_URL and REDIS_URL.")


@contextmanager
def background():
    """Run the worker inside the API process, for hosts that offer only one free service."""
    prepare()
    stop = Event()

    def work():
        try:
            run(stop)
        except Exception as exc:
            # Stop the whole service, so the host restarts it instead of leaving leads unprocessed.
            logger.error("worker_stopped type=%s", type(exc).__name__)
            os.kill(os.getpid(), signal.SIGTERM)

    thread = Thread(target=work, name="worker")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def main():
    if sys.argv[1:] == ["init-db"]:
        migrate()
        return
    if sys.argv[1:]:
        raise SystemExit("Usage: python -m inbound_desk.worker [init-db]")
    prepare()
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    run(stop)
    close_pools()


if __name__ == "__main__":
    main()
