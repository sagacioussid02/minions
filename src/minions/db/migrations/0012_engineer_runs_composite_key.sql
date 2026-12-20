-- Make engineer_runs keyable per (decision_id, task_id).
--
-- Same filename and content as the migration production already applied
-- (2026-06-07), so `minions db migrate` skips it there. Fresh installs
-- need it because PostgresEngineerRunStore upserts ON CONFLICT
-- (decision_id, task_key) (issue #198).
--
-- Before: PRIMARY KEY (decision_id). A multi-task sprint that opens N PRs
-- upserted N times into the same row, so only the last PR was tracked.
--
-- After: task_key is a plain TEXT column the application maintains (empty
-- string when task_id is NULL, the single-task case). PK is
-- (decision_id, task_key), so each task gets its own row.

ALTER TABLE engineer_runs
    ADD COLUMN IF NOT EXISTS task_key TEXT NOT NULL DEFAULT '';

UPDATE engineer_runs
SET task_key = COALESCE(payload->>'task_id', '')
WHERE task_key = '';

ALTER TABLE engineer_runs DROP CONSTRAINT IF EXISTS engineer_runs_pkey;
ALTER TABLE engineer_runs ADD PRIMARY KEY (decision_id, task_key);
