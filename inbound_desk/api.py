"""HTTP API: signed intake, and the password-protected console with its reads and actions."""
import base64
import hmac
import logging
import os
import re
import time
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from psycopg.types.json import Jsonb
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import reports
from .auth import (SESSION_COOKIE, SESSION_SECONDS, correct_password, issue_session, require_sign_in, valid_session,
                   validate_secrets)
from .config import PACKAGE, enabled, is_demo, lead_source, validate_source
from .db import close_pools, database
from .demo import scenario
from .models import Lead, Review, SignIn

WEB = PACKAGE / "web"
MAX_BODY = 16384
RETRY_ALLOWANCE = 3
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    validate_source()
    validate_secrets()
    if enabled("RUN_WORKER"):
        from .worker import background
    else:
        background = nullcontext
    with background():
        yield
    close_pools()


app = FastAPI(title="Inbound Desk", lifespan=lifespan, openapi_url=None)


@app.middleware("http")
async def response_headers(request, call_next):
    response = await call_next(request)
    # Static files revalidate with their ETag. Everything else may hold lead data.
    response.headers["Cache-Control"] = "no-cache" if request.url.path.startswith("/assets/") else "no-store"
    response.headers.update(SECURITY_HEADERS)
    return response


@app.exception_handler(psycopg.Error)
async def storage_error(request, exc):
    logger.warning("api_storage_unavailable type=%s", type(exc).__name__)
    return JSONResponse({"detail": "storage_unavailable"}, status_code=503, headers={"Retry-After": "5"})


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    return JSONResponse({"detail": "invalid_request"}, status_code=422)


# Health

@app.get("/health/live")
def live():
    return {"status": "live"}


@app.get("/health/ready")
def ready():
    if not os.getenv("WEBHOOK_SECRET") or not os.getenv("CONSOLE_PASSWORD"):
        raise HTTPException(503, "configuration_unavailable")
    with database(readonly=True) as conn:
        conn.execute("SELECT category,alert,received_at FROM inbound.jobs LIMIT 0")
        conn.execute("SELECT id,actor FROM inbound.audit LIMIT 0")
        conn.execute("SELECT last_seen FROM inbound.workers LIMIT 0")
    return {"status": "ready"}


# Intake

def accept(source, lead, actor="engine"):
    payload = lead.model_dump()
    with database() as conn:
        job = conn.execute("""INSERT INTO inbound.jobs (job_id, source, event_id, payload)
            VALUES (%s,%s,%s,%s) ON CONFLICT (source,event_id) DO NOTHING RETURNING job_id,status""",
            (uuid4(), source, lead.event_id, Jsonb(payload))).fetchone()
        created = job is not None
        if created:
            conn.execute("INSERT INTO inbound.audit(job_id,state,actor) VALUES (%s,'queued',%s)",
                         (job["job_id"], actor))
        else:
            job = conn.execute("SELECT job_id,status,payload FROM inbound.jobs WHERE source=%s AND event_id=%s",
                               (source, lead.event_id)).fetchone()
            if job.pop("payload") != payload:
                raise HTTPException(409, "event_conflict")
    job["job_id"] = str(job["job_id"])
    return JSONResponse(job, status_code=202 if created else 200, headers={"Location": "/v1/jobs/" + job["job_id"]})


@app.post("/v1/sources/{source}/leads")
async def intake(source: str, request: Request):
    if request.headers.get("content-type", "").split(";")[0].lower() != "application/json":
        raise HTTPException(415, "unsupported_media")
    stamp = request.headers.get("x-timestamp", "")
    secret = os.getenv("WEBHOOK_SECRET")
    signature = request.headers.get("x-signature", "")
    if (source != lead_source() or not secret or not re.fullmatch(r"[0-9]{1,11}", stamp)
            or abs(time.time() - int(stamp)) > 300 or not re.fullmatch(r"[a-f0-9]{64}", signature)):
        raise HTTPException(401, "unauthorized")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise HTTPException(413, "too_large")
        body.extend(chunk)
    expected = hmac.digest(secret.encode(), stamp.encode() + b"." + body, "sha256").hex()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(401, "unauthorized")
    try:
        lead = Lead.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "invalid_lead") from None
    return await run_in_threadpool(accept, source, lead)


# Console session

@app.post("/v1/session")
def sign_in(credentials: SignIn, request: Request):
    if not correct_password(credentials.password):
        raise HTTPException(401, "unauthorized")
    response = JSONResponse({"signed_in": True})
    response.set_cookie(SESSION_COOKIE, issue_session(), max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=request.url.hostname not in {"127.0.0.1", "localhost"})
    return response


@app.get("/v1/session")
def read_session(request: Request):
    """Tell the console whether to show the sign-in form. Signed-out visitors learn nothing else."""
    if not valid_session(request.cookies.get(SESSION_COOKIE, "")):
        return {"signed_in": False}
    return {"signed_in": True, "demo": is_demo()}


@app.delete("/v1/session", status_code=204)
def sign_out():
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, httponly=True, samesite="strict")
    return response


# Reads

@app.get("/v1/analytics", dependencies=[Depends(require_sign_in)])
def analytics(days: Literal["7", "30", "90"] = "30"):
    with database(readonly=True) as conn:
        return reports.analytics(conn, lead_source(), int(days))


@app.get("/v1/system", dependencies=[Depends(require_sign_in)])
def system():
    with database(readonly=True) as conn:
        return reports.system(conn, lead_source())


def encode_cursor(row):
    return base64.urlsafe_b64encode(f"{row['received_at'].isoformat()}|{row['job_id']}".encode()).decode()


def decode_cursor(value):
    try:
        received, job_id = base64.urlsafe_b64decode(value.encode()).decode().split("|")
        stamp = datetime.fromisoformat(received)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp, UUID(job_id)
    except ValueError:
        raise HTTPException(422, "invalid_request") from None


@app.get("/v1/jobs", dependencies=[Depends(require_sign_in)])
def list_jobs(
    status: Literal["queued", "processing", "retry_wait", "completed", "failed"] | None = None,
    category: Literal["Job offer", "Paid project", "Networking", "Manual Review", "Disqualified"] | None = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    search: Annotated[str | None, Query(min_length=1, max_length=100, pattern=r"^[^\x00]+$")] = None,
):
    filters, params = ["source=%s"], [lead_source()]
    for clause, value in (("status=%s", status), ("category=%s", category),
                          ("strpos(lower(concat_ws(' ', payload->>'name', payload->>'email', payload->>'company')), lower(%s))>0",
                           search)):
        if value:
            filters.append(clause)
            params.append(value)
    if cursor:
        filters.append("(received_at,job_id) < (%s,%s)")
        params.extend(decode_cursor(cursor))
    with database(readonly=True) as conn:
        rows = conn.execute(f"""SELECT job_id, payload->>'name' AS name, payload->>'company' AS company,
            left(payload->>'message', 140) AS preview, status, category, decision->>'reason_code' AS reason_code,
            error_code, review IS NOT NULL AS reviewed, received_at FROM inbound.jobs
            WHERE {' AND '.join(filters)} ORDER BY received_at DESC, job_id DESC LIMIT %s""",
            (*params, limit + 1)).fetchall()
    page = rows[:limit]
    return {"items": page, "next_cursor": encode_cursor(page[-1]) if len(rows) > limit else None}


@app.get("/v1/jobs/{job_id}", dependencies=[Depends(require_sign_in)])
def read_job(job_id: UUID):
    with database(readonly=True) as conn:
        job = conn.execute("""SELECT job_id, payload - 'event_id' AS lead, status, attempt_count, attempt_limit, category,
            decision, review, hubspot, alert, error_code, received_at FROM inbound.jobs
            WHERE job_id=%s AND source=%s""", (job_id, lead_source())).fetchone()
        if not job:
            raise HTTPException(404, "missing_job")
        job["history"] = conn.execute("""SELECT state,actor,detail,recorded_at FROM inbound.audit
            WHERE job_id=%s ORDER BY id""", (job_id,)).fetchall()
    return job


# Actions

def requeue(conn, job_id, detail):
    # attempt_count only grows, so a stalled worker from an earlier run stays fenced off.
    conn.execute("""UPDATE inbound.jobs SET status='queued', error_code=NULL, lease_until=NULL,
        next_dispatch=now(), attempt_limit=attempt_count+%s WHERE job_id=%s""", (RETRY_ALLOWANCE, job_id))
    conn.execute("INSERT INTO inbound.audit(job_id,state,actor,detail) VALUES (%s,'queued','owner',%s)",
                 (job_id, detail))


def lock_job(conn, job_id):
    job = conn.execute("SELECT status,category FROM inbound.jobs WHERE job_id=%s AND source=%s FOR UPDATE",
                       (job_id, lead_source())).fetchone()
    if not job:
        raise HTTPException(404, "missing_job")
    return job


@app.post("/v1/jobs/{job_id}/review", status_code=202, dependencies=[Depends(require_sign_in)])
def review_job(job_id: UUID, review: Review):
    with database() as conn:
        job = lock_job(conn, job_id)
        if (job["status"] != "completed" or job["category"] != review.expected_category
                or job["category"] == review.category):
            raise HTTPException(409, "review_conflict")
        conn.execute("""UPDATE inbound.jobs SET review=jsonb_build_object('category',%s::text,'from',%s::text,
            'note',%s::text,'at',now()) WHERE job_id=%s""",
                     (review.category, review.expected_category, review.note, job_id))
        conn.execute("INSERT INTO inbound.audit(job_id,state,actor,detail) VALUES (%s,'reviewed','owner',%s)",
                     (job_id, review.category))
        requeue(conn, job_id, "sync_review")
    return {"job_id": str(job_id), "status": "queued", "category": review.category}


@app.post("/v1/jobs/{job_id}/retry", status_code=202, dependencies=[Depends(require_sign_in)])
def retry_job(job_id: UUID):
    with database() as conn:
        if lock_job(conn, job_id)["status"] != "failed":
            raise HTTPException(409, "not_failed")
        requeue(conn, job_id, "manual_retry")
    return {"job_id": str(job_id), "status": "queued"}


@app.post("/v1/demo/leads", status_code=202, dependencies=[Depends(require_sign_in)])
def create_demo_lead():
    if not is_demo():
        raise HTTPException(404, "not_a_demo")
    with database(readonly=True) as conn:
        sent = conn.execute("SELECT count(*) AS n FROM inbound.jobs WHERE source=%s AND event_id LIKE 'live-%%'",
                            (lead_source(),)).fetchone()["n"]
    return accept(lead_source(), Lead(event_id=f"live-{uuid4().hex}", **scenario(sent)), "owner")


# Console

@app.get("/")
def console():
    return FileResponse(WEB / "index.html")


app.mount("/assets", StaticFiles(directory=WEB), name="assets")
