-- Dedicated sprint close pass (clean-sprint-unblock PR-D, design D-D1):
--   jobs_kind_check gains 'sprint_close' (the close-pass job kind).
--
-- Additive and idempotent. Apply before deploying code that writes these.

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN (
        'weekly_planning', 'scrum', 'execute_approved', 'pr_sync', 'site_sentry',
        'po_judgment', 'war_room_replan', 'initiative', 'pr_review', 'proposal_check',
        'progress_summary', 'direction_session', 'dossier_analysis', 'sprint_close'
    ));
