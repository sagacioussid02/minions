-- Tenant control plane job queue (epic #212).
-- Contract: openspec/changes/tenant-control-plane/design.md, C1.
--
-- Every unit of tenant orchestration (planning, scrum, execute, PR sync) is
-- a row here before anything acts on it. A worker claims due rows with
-- FOR UPDATE SKIP LOCKED.
--
-- Lifecycle: pending → running → succeeded | dead. A failed attempt goes
-- back to pending with a later run_at, until it runs out of attempts.
--
-- The partial unique index allows one active (pending/running) job per
-- dedupe_key. A job waiting for its retry is still pending, so it stays
-- covered (amendment A1).
--
-- Idempotent: safe to apply more than once.

CREATE TABLE IF NOT EXISTS jobs (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL,
    project       TEXT,
    kind          TEXT NOT NULL
                  CHECK (kind IN ('weekly_planning', 'scrum', 'execute_approved', 'pr_sync')),
    run_at        TIMESTAMPTZ NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'running', 'succeeded', 'dead')),
    attempts      INT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts  INT NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    dedupe_key    TEXT,
    payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_error    TEXT,
    outcome       TEXT,
    claimed_by    TEXT,
    claimed_at    TIMESTAMPTZ,
    heartbeat_at  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at   TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS jobs_claim_idx ON jobs (status, run_at);
CREATE INDEX IF NOT EXISTS jobs_tenant_recent_idx ON jobs (tenant_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_dedupe_idx
    ON jobs (dedupe_key)
    WHERE dedupe_key IS NOT NULL AND status IN ('pending', 'running');

-- Same isolation as every other tenant table: permissive when app.tenant_id
-- is unset (the worker's claim and the web, which filters by tenant_id
-- itself), restricted to that tenant when it is set (handlers run in
-- tenant_scope).
ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies WHERE tablename = 'jobs' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON jobs
            USING (
                tenant_id = COALESCE(
                    NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id
                )
            )
            WITH CHECK (
                tenant_id = COALESCE(
                    NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id
                )
            );
    END IF;
END
$$;

-- Prod's application role (org repo migration 0015_tenant_rls) needs access
-- too. Its default privileges should already cover new tables; this makes
-- it explicit and is a no-op where the role doesn't exist.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON jobs TO minions_app;
    END IF;
END
$$;
