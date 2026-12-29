-- company-knowledge K-2: one additive table, the freshness record of every
-- refresh attempt. A row is the attempt's claim while ``outcome`` is
-- 'in_flight' (its fencing epoch and lease), and its result afterwards.
-- Epochs only grow per (tenant, project, generation). No existing table is
-- altered; RLS and grants follow 0065.

CREATE TABLE IF NOT EXISTS project_intelligence_refresh_receipts (
    id                 UUID PRIMARY KEY,
    tenant_id          UUID NOT NULL,
    project_id         UUID NOT NULL,
    generation         INTEGER NOT NULL CHECK (generation >= 1),
    reason             TEXT NOT NULL,
    epoch              INTEGER NOT NULL CHECK (epoch >= 1),
    outcome            TEXT NOT NULL CHECK (outcome IN
                           ('in_flight', 'written', 'unchanged', 'superseded',
                            'skipped', 'failed')),
    reason_code        TEXT,
    message            TEXT,
    requested_sha      TEXT,
    observed_sha       TEXT,
    fingerprint        TEXT,
    roster_hash        TEXT,
    direction_revision TEXT,
    baseline_id        UUID,
    version            INTEGER,
    started_at         TIMESTAMPTZ NOT NULL,
    lease_expires_at   TIMESTAMPTZ NOT NULL,
    finished_at        TIMESTAMPTZ,
    due_at             TIMESTAMPTZ,
    overdue            BOOLEAN NOT NULL DEFAULT FALSE,
    CONSTRAINT project_intelligence_refresh_receipts_epoch
        UNIQUE (tenant_id, project_id, generation, epoch)
);
CREATE INDEX IF NOT EXISTS project_intelligence_refresh_receipts_scope
    ON project_intelligence_refresh_receipts (tenant_id, project_id, generation, started_at);

ALTER TABLE project_intelligence_refresh_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_intelligence_refresh_receipts FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'project_intelligence_refresh_receipts'
          AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON project_intelligence_refresh_receipts
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id));
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE ON project_intelligence_refresh_receipts TO minions_app;
    END IF;
END
$$;
