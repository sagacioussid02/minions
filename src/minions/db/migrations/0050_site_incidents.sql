-- #532: per-(tenant, project, check) site-incident state for Site Sentry.
-- One row per health check: the probe streak (consecutive failures /
-- successes) and the current incident cycle — when it opened, the
-- Decision + Task filed for it, whether it aged into the blocker
-- escalation (#519), and how it resolved. While an incident is open,
-- further failures update this row; they never create a second one.
--
-- tenant_id is TEXT, not UUID: the Python layer keys this state by the
-- resolved tenant string (a UUID for tenants, the founder id for the
-- founder), matching site_health_samples' keying so the console can
-- join the two under the session tenant.
--
-- Additive and idempotent. Apply before deploying code that writes it.

CREATE TABLE IF NOT EXISTS site_incidents (
    tenant_id             TEXT NOT NULL,
    project               TEXT NOT NULL,
    check_path            TEXT NOT NULL,
    url                   TEXT NOT NULL DEFAULT '',
    status                TEXT NOT NULL DEFAULT 'tracking',
    consecutive_failures  INTEGER NOT NULL DEFAULT 0,
    consecutive_successes INTEGER NOT NULL DEFAULT 0,
    incident_id           TEXT,
    decision_id           TEXT,
    task_id               TEXT,
    expected              TEXT NOT NULL DEFAULT 'HTTP 200',
    actual                TEXT,
    first_failed_at       TIMESTAMPTZ,
    opened_at             TIMESTAMPTZ,
    last_failed_at        TIMESTAMPTZ,
    last_seen_at          TIMESTAMPTZ,
    failure_count         INTEGER NOT NULL DEFAULT 0,
    escalated_at          TIMESTAMPTZ,
    resolved_at           TIMESTAMPTZ,
    resolution            TEXT,
    created_at            TIMESTAMPTZ NOT NULL,
    updated_at            TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, project, check_path)
);

ALTER TABLE site_incidents ENABLE ROW LEVEL SECURITY;
ALTER TABLE site_incidents FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies WHERE tablename = 'site_incidents' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON site_incidents
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), ''), tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), ''), tenant_id));
    END IF;
END
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON site_incidents TO minions_app;
    END IF;
END
$$;
