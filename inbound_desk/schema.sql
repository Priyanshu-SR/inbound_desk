-- Additive and safe to run again.
CREATE SCHEMA IF NOT EXISTS inbound;

CREATE TABLE IF NOT EXISTS inbound.jobs (
    job_id uuid PRIMARY KEY,
    source text NOT NULL,
    event_id text NOT NULL,
    payload jsonb NOT NULL,
    status text NOT NULL DEFAULT 'queued',
    attempt_count integer NOT NULL DEFAULT 0,
    attempt_limit integer NOT NULL DEFAULT 3,
    next_dispatch timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,
    error_code text,
    -- The rules' decision, saved before HubSpot is called so a retry never repeats a paid lookup.
    decision jsonb,
    -- My own choice, kept beside the rules' decision instead of replacing it.
    review jsonb,
    hubspot jsonb,
    alert jsonb,
    received_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz,
    category text GENERATED ALWAYS AS (COALESCE(review->>'category', decision->>'category')) STORED,
    UNIQUE (source, event_id)
);
CREATE INDEX IF NOT EXISTS jobs_due ON inbound.jobs(next_dispatch) WHERE status='queued';
CREATE INDEX IF NOT EXISTS jobs_retry_due ON inbound.jobs(next_dispatch) WHERE status='retry_wait';
CREATE INDEX IF NOT EXISTS jobs_expired ON inbound.jobs(lease_until) WHERE status='processing';
CREATE INDEX IF NOT EXISTS jobs_recent ON inbound.jobs(source, received_at DESC, job_id DESC);
CREATE INDEX IF NOT EXISTS jobs_review ON inbound.jobs(source, received_at DESC, job_id DESC)
    WHERE status='completed' AND category='Manual Review';

CREATE TABLE IF NOT EXISTS inbound.audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES inbound.jobs,
    state text NOT NULL,
    actor text NOT NULL DEFAULT 'engine',
    detail text,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_job_history ON inbound.audit(job_id, id);

-- One running total for the database, so several workers cannot overspend together.
CREATE TABLE IF NOT EXISTS inbound.apollo_budget (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    requests bigint NOT NULL DEFAULT 0 CHECK (requests >= 0)
);
INSERT INTO inbound.apollo_budget DEFAULT VALUES ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS inbound.apollo_company_cache (
    domain text PRIMARY KEY,
    profile jsonb,
    expires_at timestamptz,
    reservation bigint NOT NULL,
    reserved_until timestamptz
);

CREATE TABLE IF NOT EXISTS inbound.workers (
    source text NOT NULL,
    worker_id uuid NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    last_seen timestamptz NOT NULL DEFAULT now(),
    integrations jsonb NOT NULL,
    PRIMARY KEY (source, worker_id)
);
