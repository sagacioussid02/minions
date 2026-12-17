-- Project direction (openspec project-direction, task 0).
--   project_baselines   what a repo looked like when minions started (a fact
--                       record from the first profile, written once)
--   project_summaries   the current "what changed" points per project,
--                       written from merged PRs' changed paths
--   project_directions  versions of the crew's 10-sprint direction
-- jobs.kind gains 'progress_summary' and 'direction_session'.
--
-- Additive and idempotent. Apply before deploying code that writes these.

CREATE TABLE IF NOT EXISTS project_baselines (
    tenant_id    UUID NOT NULL,
    project      TEXT NOT NULL,
    captured_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source       TEXT NOT NULL CHECK (source IN ('onboarding', 'reconstructed')),
    head_sha     TEXT,
    facts        JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (tenant_id, project)
);

CREATE TABLE IF NOT EXISTS project_summaries (
    tenant_id          UUID NOT NULL,
    project            TEXT NOT NULL,
    generated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    through_merged_at  TIMESTAMPTZ,
    functional         JSONB NOT NULL DEFAULT '[]'::jsonb,
    non_functional     JSONB NOT NULL DEFAULT '[]'::jsonb,
    writer             TEXT NOT NULL CHECK (writer IN ('model', 'fallback')),
    cost_usd           NUMERIC(10, 4) NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, project)
);

CREATE TABLE IF NOT EXISTS project_directions (
    id              UUID PRIMARY KEY,
    tenant_id       UUID NOT NULL,
    project         TEXT NOT NULL,
    version         INTEGER NOT NULL CHECK (version >= 1),
    status          TEXT NOT NULL CHECK (status IN ('draft', 'proposed', 'approved', 'superseded')),
    body            JSONB NOT NULL,
    decision_id     UUID,
    meeting_run_id  TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    approved_at     TIMESTAMPTZ,
    superseded_at   TIMESTAMPTZ,
    UNIQUE (tenant_id, project, version)
);

-- At most one approved and one in-flight (draft or proposed) version per project.
CREATE UNIQUE INDEX IF NOT EXISTS project_directions_one_approved
    ON project_directions (tenant_id, project) WHERE status = 'approved';
CREATE UNIQUE INDEX IF NOT EXISTS project_directions_one_pending
    ON project_directions (tenant_id, project) WHERE status IN ('draft', 'proposed');

ALTER TABLE project_baselines ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_baselines FORCE ROW LEVEL SECURITY;
ALTER TABLE project_summaries ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_summaries FORCE ROW LEVEL SECURITY;
ALTER TABLE project_directions ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_directions FORCE ROW LEVEL SECURITY;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['project_baselines', 'project_summaries', 'project_directions'] LOOP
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
        GRANT SELECT, INSERT, UPDATE, DELETE ON project_baselines TO minions_app;
        GRANT SELECT, INSERT, UPDATE, DELETE ON project_summaries TO minions_app;
        GRANT SELECT, INSERT, UPDATE, DELETE ON project_directions TO minions_app;
    END IF;
END
$$;

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN (
        'weekly_planning', 'scrum', 'execute_approved', 'pr_sync', 'site_sentry',
        'po_judgment', 'war_room_replan', 'initiative', 'pr_review', 'proposal_check',
        'progress_summary', 'direction_session'
    ));
