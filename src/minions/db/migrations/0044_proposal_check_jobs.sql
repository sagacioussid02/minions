-- Proposal lifecycle (#389): jobs.kind accepts 'proposal_check', the periodic
-- re-check of a tenant's pending sprint proposals (re-validate against the
-- repo, withdraw what no longer holds, nudge the owner once when one ages).
--
-- Additive and idempotent. Apply before deploying the worker that enqueues it.

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN (
        'weekly_planning', 'scrum', 'execute_approved', 'pr_sync', 'site_sentry',
        'po_judgment', 'war_room_replan', 'initiative', 'pr_review', 'proposal_check'
    ));
