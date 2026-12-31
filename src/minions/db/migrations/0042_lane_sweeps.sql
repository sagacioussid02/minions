-- Lanes (openspec always-busy-crew, task 1): lane_sweeps records that a lane
-- of a project was swept, and what the sweep found, so HQ can say "swept 12
-- minutes ago, nothing found" from a record instead of guessing.
--
-- Additive and idempotent.

CREATE TABLE IF NOT EXISTS lane_sweeps (
    id             BIGSERIAL PRIMARY KEY,
    tenant_id      UUID NOT NULL,
    project        TEXT NOT NULL,
    lane           TEXT NOT NULL CHECK (lane IN (
                       'feature', 'bug', 'review', 'security', 'devops',
                       'maintainability', 'infrastructure', 'incident', 'enhancement')),
    swept_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    signals_found  INTEGER NOT NULL DEFAULT 0 CHECK (signals_found >= 0),
    outcome        TEXT NOT NULL CHECK (outcome IN ('found', 'nothing_found', 'skipped', 'error')),
    detail         TEXT
);

CREATE INDEX IF NOT EXISTS lane_sweeps_latest_idx
    ON lane_sweeps (tenant_id, project, lane, swept_at DESC);

ALTER TABLE lane_sweeps ENABLE ROW LEVEL SECURITY;
ALTER TABLE lane_sweeps FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies WHERE tablename = 'lane_sweeps' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON lane_sweeps
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id));
    END IF;
END
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON lane_sweeps TO minions_app;
        GRANT USAGE, SELECT ON SEQUENCE lane_sweeps_id_seq TO minions_app;
    END IF;
END
$$;
