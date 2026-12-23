-- Site-health sample provenance (One Source of Truth PR 5 task 6).
--
-- Every sample gains a provenance: 'probe' for real probe writes, and
-- 'demo-seed' for the synthetic rows scripts/seed_sentry_demo.py plants
-- (projects Aurora / Beacon / Cinder). Existing rows default to 'probe'
-- except the demo-seed projects, which the backfill below identifies
-- by their provenance signature (the seed script's own project names)
-- and quarantines: quarantined rows stay in the table for audit but
-- are excluded from every read path.
--
-- Additive and idempotent.

ALTER TABLE site_health_samples ADD COLUMN IF NOT EXISTS provenance TEXT NOT NULL DEFAULT 'probe';
ALTER TABLE site_health_samples ADD COLUMN IF NOT EXISTS quarantined_at TIMESTAMPTZ;

UPDATE site_health_samples
   SET provenance = 'demo-seed',
       quarantined_at = COALESCE(quarantined_at, NOW())
 WHERE project IN ('Aurora', 'Beacon', 'Cinder')
   AND provenance = 'probe';
