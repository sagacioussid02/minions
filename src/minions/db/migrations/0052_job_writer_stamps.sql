-- Writer stamps on job-queue rows (One Source of Truth PR 1, design D3).
-- Same three stamps as migration 0051 puts on run records:
--   writer_fleet / writer_commit / writer_db — which fleet queued the
--   job, from which deployment, into which database (runtime fingerprint
--   + expected-vs-runtime comparison result; never a connection string).
-- Claim provenance already exists (claimed_by); execution provenance
-- lives on the job's run record — the worker starts the run with the
-- job's id — so the queue row only needs its creator's stamp.
--
-- Additive and idempotent: new nullable columns only. The jobs table's
-- RLS policies (migration 0027) already cover the new columns.

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS writer_fleet TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS writer_commit TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS writer_db TEXT;
