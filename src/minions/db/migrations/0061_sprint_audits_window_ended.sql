-- Let sprint audits record window_ended (sprint-timebox close reason).
--
-- 0048 allowed only all_tasks_ended / next_plan_approved. Since the
-- sprint window landed, closed_by also returns window_ended, and every
-- such audit insert failed the check: the close pass wrote a failed
-- audit receipt, no terminal receipt, and planning stayed gated on the
-- sprint (go-tally Sprint 1, Dec 26). This widens the check only; no
-- row changes.

ALTER TABLE sprint_audits DROP CONSTRAINT IF EXISTS sprint_audits_closed_by_check;
ALTER TABLE sprint_audits
    ADD CONSTRAINT sprint_audits_closed_by_check
    CHECK (closed_by IN ('all_tasks_ended', 'next_plan_approved', 'window_ended'));
