"""Read models for the console. All days are UTC and every window ends now."""
from .sorting import DISQUALIFIED, JOB, NETWORKING, PHRASES, PROJECT, REVIEW, RULES_VERSION

STALE_WORKER_SECONDS = 90
# Column names used by the console's charts.
COUNTS = {"job_offer": JOB, "paid_project": PROJECT, "networking": NETWORKING, "manual_review": REVIEW,
          "disqualified": DISQUALIFIED}
BY_CATEGORY = ", ".join(f"count(*) FILTER (WHERE category='{name}') AS {key}" for key, name in COUNTS.items())


def _totals(conn, source, start, end):
    return conn.execute(f"""SELECT count(*) AS received, {BY_CATEGORY},
        count(*) FILTER (WHERE decision IS NOT NULL) AS decided,
        count(*) FILTER (WHERE decision->>'category' <> '{REVIEW}') AS automatic
        FROM inbound.jobs WHERE source=%s
        AND received_at >= now()-%s*interval '1 day' AND received_at < now()-%s*interval '1 day'""",
                        (source, start, end)).fetchone()


def analytics(conn, source, days):
    scope = "source=%s AND received_at >= now()-%s*interval '1 day'"
    daily = conn.execute(f"""WITH leads AS (
            SELECT (received_at AT TIME ZONE 'UTC')::date AS day, category FROM inbound.jobs WHERE {scope})
        SELECT d::date AS day, {BY_CATEGORY}, count(leads.day) FILTER (WHERE category IS NULL) AS unsorted
        FROM generate_series((now() AT TIME ZONE 'UTC')::date - %s::int, (now() AT TIME ZONE 'UTC')::date, '1 day') d
        LEFT JOIN leads ON leads.day=d::date GROUP BY d ORDER BY d""", (source, days, days - 1)).fetchall()
    reasons = conn.execute(f"""SELECT decision->>'reason_code' AS reason, count(*) AS leads FROM inbound.jobs
        WHERE {scope} AND decision->>'category'='{REVIEW}' GROUP BY 1 ORDER BY 2 DESC, 1""", (source, days)).fetchall()
    waiting = conn.execute(f"""SELECT count(*) AS leads, min(received_at) AS oldest FROM inbound.jobs
        WHERE source=%s AND status='completed' AND category='{REVIEW}'""", (source,)).fetchone()
    return {"days": days, "current": _totals(conn, source, days, 0), "previous": _totals(conn, source, days * 2, days),
            "daily": daily, "review_reasons": reasons, "waiting": waiting}


def system(conn, source):
    queue = conn.execute("""SELECT count(*) FILTER (WHERE status='queued') AS queued,
        count(*) FILTER (WHERE status='processing') AS processing,
        count(*) FILTER (WHERE status='retry_wait') AS retry_wait,
        count(*) FILTER (WHERE status='failed') AS failed FROM inbound.jobs
        WHERE source=%s AND status<>'completed'""", (source,)).fetchone()
    workers = conn.execute("""SELECT worker_id, started_at, last_seen, integrations,
        last_seen > now()-%s*interval '1 second' AS online FROM inbound.workers WHERE source=%s
        ORDER BY last_seen DESC LIMIT 10""", (STALE_WORKER_SECONDS, source)).fetchall()
    failures = conn.execute("""SELECT error_code, count(*) AS leads FROM inbound.jobs
        WHERE source=%s AND status='failed' GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 10""", (source,)).fetchall()
    # Leads that still wait for me and that no alert mentioned.
    missed = conn.execute("""SELECT count(*) AS leads FROM inbound.jobs WHERE source=%s AND review IS NULL
        AND alert->'channel'='null'::jsonb AND received_at >= now()-interval '30 days'""", (source,)).fetchone()
    budget = conn.execute("SELECT requests FROM inbound.apollo_budget WHERE singleton").fetchone()
    return {"queue": queue, "workers": workers, "failures": failures, "missed_alerts": missed["leads"], "apollo_requests": budget["requests"],
            "rules": {"version": RULES_VERSION, "phrases": sum(map(len, PHRASES.values()))}}
