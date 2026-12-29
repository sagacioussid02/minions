-- Run records (openspec run-records, task 0).
--   runs        one record per unit of work (job, analysis, plan, direction,
--               sprint task, PR, review, merge, summary), nested by parent_id,
--               with an explicit state. The CHECK constraints refuse an
--               implicit state: waiting needs waiting_on, failed needs a
--               typed failure, and a finished run needs finished_at.
--   run_events  append-only steps per run; retries and adjustments are
--               recorded here, never overwritten.
-- cost_log.run_id and jobs.run_id link existing rows to their run.
--
-- Additive and idempotent: new tables and new nullable columns only.

CREATE TABLE IF NOT EXISTS runs (
    id            UUID PRIMARY KEY,
    tenant_id     UUID NOT NULL,
    project       TEXT,
    kind          TEXT NOT NULL CHECK (kind IN (
                      'job', 'analysis', 'plan', 'direction', 'sprint_task',
                      'pr', 'review', 'merge', 'summary', 'other')),
    parent_id     UUID REFERENCES runs(id),
    subject       JSONB NOT NULL DEFAULT '{}'::jsonb,
    title         TEXT NOT NULL,
    actor         TEXT,
    state         TEXT NOT NULL CHECK (state IN (
                      'queued', 'running', 'waiting', 'succeeded', 'failed', 'cancelled')),
    waiting_on    JSONB,
    failure       JSONB,
    attempts      INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    heartbeat_at  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at    TIMESTAMPTZ,
    finished_at   TIMESTAMPTZ,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT runs_waiting_says_on_what CHECK (
        state <> 'waiting'
        OR (waiting_on IS NOT NULL AND waiting_on->>'kind' IN (
            'owner_answer', 'owner_approval', 'ci', 'review', 'retry_at', 'run', 'external'))
    ),
    CONSTRAINT runs_failed_has_failure CHECK (
        state <> 'failed'
        OR (failure IS NOT NULL
            AND failure->>'kind' IN ('machinery', 'work', 'policy')
            AND COALESCE(failure->>'step', '') <> '')
    ),
    CONSTRAINT runs_finished_has_time CHECK (
        state NOT IN ('succeeded', 'failed', 'cancelled') OR finished_at IS NOT NULL
    )
);

CREATE INDEX IF NOT EXISTS runs_tenant_project_state_idx
    ON runs (tenant_id, project, state, updated_at DESC);
CREATE INDEX IF NOT EXISTS runs_parent_idx ON runs (parent_id) WHERE parent_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS runs_live_idx
    ON runs (tenant_id, updated_at DESC) WHERE state IN ('queued', 'running', 'waiting');

CREATE TABLE IF NOT EXISTS run_events (
    id         BIGSERIAL PRIMARY KEY,
    run_id     UUID NOT NULL REFERENCES runs(id),
    tenant_id  UUID NOT NULL,
    at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    step       TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN (
                   'started', 'done', 'retried', 'adjusted', 'waiting', 'resumed',
                   'failed', 'note')),
    detail     JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS run_events_run_idx ON run_events (run_id, at);

ALTER TABLE cost_log ADD COLUMN IF NOT EXISTS run_id UUID;
CREATE INDEX IF NOT EXISTS cost_log_run_idx ON cost_log (run_id) WHERE run_id IS NOT NULL;

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS run_id UUID;

ALTER TABLE runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE runs FORCE ROW LEVEL SECURITY;
ALTER TABLE run_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE run_events FORCE ROW LEVEL SECURITY;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['runs', 'run_events'] LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE tablename = t AND policyname = 'tenant_isolation'
        ) THEN
            EXECUTE format(
                'CREATE POLICY tenant_isolation ON %I '
                'USING (tenant_id = COALESCE('
                'NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid, tenant_id)) '
                'WITH CHECK (tenant_id = COALESCE('
                'NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid, tenant_id))',
                t
            );
        END IF;
    END LOOP;
END
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON runs TO minions_app;
        GRANT SELECT, INSERT ON run_events TO minions_app;
        GRANT USAGE, SELECT ON SEQUENCE run_events_id_seq TO minions_app;
    END IF;
END
$$;
