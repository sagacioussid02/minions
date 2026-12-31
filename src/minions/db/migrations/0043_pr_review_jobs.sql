-- Autonomy (always-busy-crew task 3): jobs.kind accepts 'pr_review', the
-- crew review of a tenant's open PRs with the merge gates in shadow mode.
--
-- Additive and idempotent.

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN (
        'weekly_planning', 'scrum', 'execute_approved', 'pr_sync', 'site_sentry',
        'po_judgment', 'war_room_replan', 'initiative', 'pr_review'
    ));
