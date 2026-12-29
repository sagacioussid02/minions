-- Redesign Phase 1 schema (openspec sprint-audit task 0, dossier-at-onboarding task 0).
--   sprint_audits     one verdict per closed sprint (valid / thin / invalid) with
--                     its reasons and the per-PR facts behind them. Insert only:
--                     a re-audit under new rules is a new rules_version row.
--   jobs_kind_check   gains 'dossier_analysis' (the onboarding analysis job).
--
-- Additive and idempotent. Apply before deploying code that writes these.

CREATE TABLE IF NOT EXISTS sprint_audits (
    id             UUID PRIMARY KEY,
    tenant_id      UUID NOT NULL,
    project        TEXT NOT NULL,
    decision_id    TEXT NOT NULL CHECK (decision_id <> ''),
    sprint_number  INTEGER,
    verdict        TEXT NOT NULL CHECK (verdict IN ('valid', 'thin', 'invalid')),
    reasons        JSONB NOT NULL CHECK (jsonb_typeof(reasons) = 'array'),
    prs            JSONB NOT NULL CHECK (jsonb_typeof(prs) = 'array'),
    closed_by      TEXT NOT NULL CHECK (closed_by IN ('all_tasks_ended', 'next_plan_approved')),
    rules_version  TEXT NOT NULL CHECK (rules_version <> ''),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT sprint_audits_one_per_rules UNIQUE (tenant_id, decision_id, rules_version)
);

CREATE INDEX IF NOT EXISTS sprint_audits_project_idx
    ON sprint_audits (tenant_id, project, created_at DESC);

ALTER TABLE sprint_audits ENABLE ROW LEVEL SECURITY;
ALTER TABLE sprint_audits FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies WHERE tablename = 'sprint_audits' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON sprint_audits
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id));
    END IF;
END
$$;

-- Verdicts are a record: the app inserts and reads, never rewrites.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT ON sprint_audits TO minions_app;
    END IF;
END
$$;

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN (
        'weekly_planning', 'scrum', 'execute_approved', 'pr_sync', 'site_sentry',
        'po_judgment', 'war_room_replan', 'initiative', 'pr_review', 'proposal_check',
        'progress_summary', 'direction_session', 'dossier_analysis'
    ));
