-- The public issue for an incident (openspec self-healing-ops D4).
--
-- issue_number already exists (0032). These record what the issue last told
-- the public and when, so later changes become at most one comment an hour.
--
-- Idempotent: safe to apply more than once.

ALTER TABLE incidents ADD COLUMN IF NOT EXISTS issue_published JSONB;
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS issue_updated_at TIMESTAMPTZ;
