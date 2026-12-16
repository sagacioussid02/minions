-- Tenant Site Sentry alert state (epic #262, openspec tenant-site-sentry D5).
--
-- One row per tenant project: is the site's alert open, how many probes in
-- a row failed or passed, and whether the owner has been told. The worker
-- updates it after every probe, inside the tenant's tenant_scope.
--
-- Why not site_alert_state (which D5 first named): that table already
-- exists in production for the founder's own Sentry (org repo), with
-- PRIMARY KEY (project, check_path) and no tenant_id in the key. Two tenants
-- with a project of the same name would collide on it, and under forced RLS
-- the second tenant's upsert would hit a row it can't see. Changing that key
-- would break the founder cron's ON CONFLICT, so tenant alerts get their own
-- table keyed by tenant.
--
-- Idempotent: safe to apply more than once.

CREATE TABLE IF NOT EXISTS site_alerts (
    tenant_id              UUID NOT NULL,
    project                TEXT NOT NULL,
    state                  TEXT NOT NULL DEFAULT 'ok' CHECK (state IN ('ok', 'open')),
    consecutive_failures   INT NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    consecutive_successes  INT NOT NULL DEFAULT 0 CHECK (consecutive_successes >= 0),
    -- When the current (or last) alert opened, and whether its "down" email
    -- went out. A reopen inside the grace window defers that email.
    opened_at              TIMESTAMPTZ,
    notified_open          BOOLEAN NOT NULL DEFAULT FALSE,
    -- The last "all clear" the owner received; the flapping grace counts
    -- from here.
    cleared_at             TIMESTAMPTZ,
    last_notified_at       TIMESTAMPTZ,
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, project)
);

ALTER TABLE site_alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE site_alerts FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies WHERE tablename = 'site_alerts' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON site_alerts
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

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON site_alerts TO minions_app;
    END IF;
END
$$;
