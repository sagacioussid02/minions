-- Architecture suggestions (openspec leadership-kpis task 6). Additive and idempotent.
-- One row per weekly pass of the Principal Engineer over a project, whether or
-- not it found anything, so the weekly limit holds and every pass is on record.

CREATE TABLE IF NOT EXISTS pe_suggestion_passes (
    id           UUID PRIMARY KEY,
    tenant_id    UUID NOT NULL,
    project      TEXT NOT NULL,
    ran_at       TIMESTAMPTZ NOT NULL,
    outcome      TEXT NOT NULL CHECK (outcome IN ('none', 'suggested', 'dropped')),
    question_id  UUID,
    reason       TEXT
);

CREATE INDEX IF NOT EXISTS pe_suggestion_passes_project_idx
    ON pe_suggestion_passes (tenant_id, project, ran_at DESC);

ALTER TABLE pe_suggestion_passes ENABLE ROW LEVEL SECURITY;
ALTER TABLE pe_suggestion_passes FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies WHERE tablename = 'pe_suggestion_passes' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON pe_suggestion_passes
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id));
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT ON pe_suggestion_passes TO minions_app;
    END IF;
END
$$;
