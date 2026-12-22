-- War Room mode, chunk 3: cadence and escalation (openspec war-room-mode D4,
-- issue #178).
--
-- * war_rooms gains the sweep's bookkeeping: when the last digest went out
--   and when the last re-plan was queued, so each fires once per trigger.
-- * jobs.kind accepts 'war_room_replan': planning queued by a P0/P1 merge or
--   a blocker question. Its own kind, so the weekly planning schedule (keyed
--   on the last finished weekly_planning job) is untouched by it.
--
-- Additive and idempotent.

ALTER TABLE war_rooms ADD COLUMN IF NOT EXISTS last_digest_at TIMESTAMPTZ;
ALTER TABLE war_rooms ADD COLUMN IF NOT EXISTS last_replan_at TIMESTAMPTZ;

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN (
        'weekly_planning', 'scrum', 'execute_approved', 'pr_sync', 'site_sentry',
        'po_judgment', 'war_room_replan'
    ));
