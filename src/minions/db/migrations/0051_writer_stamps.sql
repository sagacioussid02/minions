-- Writer stamps on run records (One Source of Truth PR 1, design D3).
--   writer_fleet   which writer fleet produced the run (worker,
--                  github-actions:<repo>, local, or a MINIONS_FLEET name)
--   writer_commit  the deployment commit the writer was running
--   writer_db      the runtime database fingerprint the run was written
--                  to, plus the deployment-expected comparison result:
--                  "endpoint/database|verified" (or |mismatch,
--                  |match-unverified, |no-expectation) — host-derived
--                  endpoint + server database name, never a connection
--                  string — or the non-Postgres backend's name for
--                  records a JSON store wrote
-- Stamped by the run stores on first save; existing rows stay NULL, which
-- itself reads as "written before stamps existed".
--
-- Additive and idempotent: new nullable columns only. The runs table's
-- RLS policies (migration 0046) already cover the new columns.

ALTER TABLE runs ADD COLUMN IF NOT EXISTS writer_fleet TEXT;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS writer_commit TEXT;
ALTER TABLE runs ADD COLUMN IF NOT EXISTS writer_db TEXT;
