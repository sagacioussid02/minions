-- Watching the watcher (openspec self-healing-ops D1b).
--
-- One row per background component. The incident sweep writes its row on
-- every run, failed runs included; the watchdog (an hourly cron on a
-- different runner) reads it and emails the operator when the sweep has gone
-- quiet or jobs sit due and unclaimed. The watchdog keeps its own row too,
-- with the outage it last emailed about, so one outage means one "started"
-- email and one "ended" email, never one an hour.
--
-- No tenant data: errors here are the platform's own, and only the founder
-- reads them.
--
-- Idempotent: safe to apply more than once.

CREATE TABLE IF NOT EXISTS ops_heartbeats (
    component          TEXT PRIMARY KEY,            -- 'incident_sweep', 'watchdog'
    last_run_at        TIMESTAMPTZ NOT NULL,
    last_ok_at         TIMESTAMPTZ,
    last_error         TEXT,
    outage_started_at  TIMESTAMPTZ,                 -- watchdog only: the open outage
    outage_reason      TEXT,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON ops_heartbeats TO minions_app;
    END IF;
END
$$;
