-- Beta startup lifecycle, task 2: the startup record and its durable operation
-- (openspec/changes/beta-startup-lifecycle, S-1).
--
--   project_startup     one row per (tenant, project_id, generation): the phase
--                       (beta, alpha, done), its status and why it stopped;
--   startup_operations  one durable operation per (tenant, project_id,
--                       generation, phase). Onboarding completion and
--                       reconciliation share it, so two triggers can never both
--                       start a phase. It holds the current claim (attempt
--                       token and lease) and the one committed outcome.
--
-- Additive and idempotent: two new tables, no existing row changes. Nothing
-- writes them until enrollment is turned on (beta-startup-lifecycle task 7).

CREATE TABLE IF NOT EXISTS project_startup (
    tenant_id          UUID NOT NULL,
    project_id         UUID NOT NULL,
    generation         INTEGER NOT NULL CHECK (generation >= 1),
    phase              TEXT NOT NULL DEFAULT 'beta'
                           CHECK (phase IN ('beta', 'alpha', 'done')),
    status             TEXT NOT NULL DEFAULT 'awaiting_completion'
                           CHECK (status IN ('awaiting_completion', 'queued', 'running',
                                             'verified', 'partial', 'blocked', 'failed',
                                             'superseded')),
    repo_id            BIGINT,
    repo_sha           TEXT,
    baseline_ref       TEXT,
    reason             TEXT,
    block_kind         TEXT CHECK (block_kind IN ('machinery', 'budget', 'auth_transient',
                                                  'grant')),
    retry_at           TIMESTAMPTZ,
    successor_receipt  JSONB,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, project_id, generation)
);

CREATE TABLE IF NOT EXISTS startup_operations (
    id             UUID PRIMARY KEY,
    tenant_id      UUID NOT NULL,
    project_id     UUID NOT NULL,
    generation     INTEGER NOT NULL CHECK (generation >= 1),
    phase          TEXT NOT NULL CHECK (phase IN ('beta', 'alpha')),
    attempt        INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    attempt_token  UUID,
    lease_until    TIMESTAMPTZ,
    committed_at   TIMESTAMPTZ,
    outcome        JSONB,
    receipts       JSONB NOT NULL DEFAULT '[]'::jsonb,
    budget_state   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Lifetime uniqueness: one operation per generation and phase, ever.
    CONSTRAINT startup_operations_one_per_phase
        UNIQUE (tenant_id, project_id, generation, phase),
    CONSTRAINT startup_operations_record_fk
        FOREIGN KEY (tenant_id, project_id, generation)
        REFERENCES project_startup (tenant_id, project_id, generation)
);

-- The project must exist: a composite FK to tenant_projects (tenant_id,
-- project_id), added only where the web-bootstrapped table exists.
DO $$
BEGIN
    IF to_regclass('public.tenant_projects') IS NOT NULL
       AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tenant_projects_project_id_key')
       AND NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'project_startup_project_fk')
    THEN
        ALTER TABLE project_startup ADD CONSTRAINT project_startup_project_fk
            FOREIGN KEY (tenant_id, project_id)
            REFERENCES tenant_projects (tenant_id, project_id);
    END IF;
END
$$;

ALTER TABLE project_startup ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_startup FORCE ROW LEVEL SECURITY;
ALTER TABLE startup_operations ENABLE ROW LEVEL SECURITY;
ALTER TABLE startup_operations FORCE ROW LEVEL SECURITY;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['project_startup', 'startup_operations'] LOOP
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
        GRANT SELECT, INSERT, UPDATE ON project_startup TO minions_app;
        GRANT SELECT, INSERT, UPDATE ON startup_operations TO minions_app;
    END IF;
END
$$;
