-- Tenant Site Sentry runs on the job queue (#262, openspec tenant-site-sentry D3).
--
-- Widens jobs.kind to accept 'site_sentry'. Additive: every existing kind
-- stays allowed, and no row changes. The constraint is the one 0027 created
-- inline (Postgres named it jobs_kind_check). Idempotent.
--
-- site_alert_state is left alone here. It already exists in production with
-- the org repo's shape, and the alert columns land with the alerts chunk.

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN ('weekly_planning', 'scrum', 'execute_approved', 'pr_sync', 'site_sentry'));
