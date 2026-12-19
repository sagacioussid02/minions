-- Question deadlines (openspec question-deadlines D4).
--
-- Widens jobs.kind to accept 'po_judgment': the PO's judged meeting on a
-- question the owner left unanswered past its deadline. Additive: every
-- existing kind stays valid. Idempotent.

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN (
        'weekly_planning', 'scrum', 'execute_approved', 'pr_sync', 'site_sentry',
        'po_judgment'
    ));
