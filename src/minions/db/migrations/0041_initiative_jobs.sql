-- Crew initiative (#337, openspec crew-initiative phase 4): jobs.kind accepts
-- 'initiative', the daily per-project triage run for tenants that opt in.
--
-- Additive and idempotent.

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN (
        'weekly_planning', 'scrum', 'execute_approved', 'pr_sync', 'site_sentry',
        'po_judgment', 'war_room_replan', 'initiative'
    ));
