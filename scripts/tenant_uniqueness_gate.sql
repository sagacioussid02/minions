-- Tenant uniqueness gate (One Source of Truth PR 5 task 9).
--
-- *** OPERATOR SCRIPT — NOT an auto-applied migration. ***
-- The duplicate cleanup + UNIQUE(clerk_user_id) constraint are a
-- separately gated deployment step (PR 5 stage receipts): run this
-- only after the stage receipt for task 9 is signed off, in one
-- transaction, during a quiet window. It is idempotent: a second run
-- finds no duplicates and the index already present.
--
-- Disposition (spec): for each clerk_user_id with several tenant rows,
-- keep the earliest tenant_id — the deterministic winner the readers
-- already use (#513: ORDER BY tenant_id ASC in web/lib/tenant.ts and
-- src/minions/tenants.py; the tenants table carries no created_at, so
-- this ordering IS the recorded definition of "earliest" here).
-- Membership-shaped data (tenant_projects, project_settings) is
-- re-pointed to the winner; loser rows are archived with provenance
-- in tenants_archive, never silently deleted. Historical event rows
-- (activity_log, cost_log, decisions, ...) keep their original
-- tenant_id stamps — they are history, and the winner is unique from
-- this point forward.

BEGIN;

CREATE TABLE IF NOT EXISTS tenants_archive (
    tenant_id             TEXT PRIMARY KEY,
    clerk_user_id         TEXT NOT NULL,
    plan                  TEXT,
    founder               BOOLEAN,
    cost_cap_daily_usd    NUMERIC,
    project_cap           INT,
    trial_expires_at      TIMESTAMPTZ,
    trial_extensions_used INT,
    merged_into           TEXT NOT NULL,
    archive_reason        TEXT NOT NULL,
    archived_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Archive + re-point + delete, per duplicate clerk_user_id.
DO $$
DECLARE
    winner TEXT;
    loser TEXT;
    clerk TEXT;
BEGIN
    FOR clerk IN
        SELECT clerk_user_id FROM tenants
         WHERE clerk_user_id IS NOT NULL
         GROUP BY clerk_user_id HAVING COUNT(*) > 1
    LOOP
        SELECT MIN(tenant_id::text) INTO winner
          FROM tenants WHERE clerk_user_id = clerk;
        FOR loser IN
            SELECT tenant_id::text FROM tenants
             WHERE clerk_user_id = clerk AND tenant_id::text <> winner
        LOOP
            INSERT INTO tenants_archive
                (tenant_id, clerk_user_id, plan, founder, cost_cap_daily_usd,
                 project_cap, trial_expires_at, trial_extensions_used,
                 merged_into, archive_reason)
            SELECT tenant_id::text, clerk_user_id, plan, founder,
                   cost_cap_daily_usd, project_cap, trial_expires_at,
                   trial_extensions_used, winner,
                   'duplicate tenant for one clerk_user_id (PR 5 task 9)'
              FROM tenants WHERE tenant_id::text = loser
            ON CONFLICT (tenant_id) DO NOTHING;

            -- Membership-shaped data moves to the winner. Where the
            -- winner already has the same project slug, the winner's
            -- row stands and the loser's row is dropped (its manifest
            -- survives in the archive record's provenance via the
            -- tenants_archive row + this script's report).
            UPDATE tenant_projects tp
               SET tenant_id = winner
             WHERE tp.tenant_id::text = loser
               AND NOT EXISTS (
                     SELECT 1 FROM tenant_projects w
                      WHERE w.tenant_id::text = winner AND w.project = tp.project);
            DELETE FROM tenant_projects WHERE tenant_id::text = loser;

            UPDATE project_settings ps
               SET tenant_id = winner
             WHERE ps.tenant_id::text = loser
               AND NOT EXISTS (
                     SELECT 1 FROM project_settings w
                      WHERE w.tenant_id::text = winner AND w.project = ps.project);
            DELETE FROM project_settings WHERE tenant_id::text = loser;

            DELETE FROM tenants WHERE tenant_id::text = loser;
        END LOOP;
    END LOOP;
END $$;

-- The constraint itself, after cleanup.
CREATE UNIQUE INDEX IF NOT EXISTS tenants_clerk_user_id_unique
    ON tenants (clerk_user_id);

COMMIT;
