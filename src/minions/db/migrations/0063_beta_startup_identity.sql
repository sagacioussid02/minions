-- Beta startup lifecycle, task 1: identity and enrollment
-- (openspec/changes/beta-startup-lifecycle, S-0; beta-project-intelligence D-anchor).
--
-- tenant_projects gains:
--   project_id          a stable uuid per project, unique per tenant, so the new
--                       startup tables can key on (tenant_id, project_id) with
--                       composite foreign keys instead of the display name;
--   startup_mode        'legacy' for every existing and new project. Nothing in
--                       this change writes 'beta': enrollment stays off until
--                       beta-startup-lifecycle task 7;
--   current_generation  1 to start. A repo replacement will bump it, fencing the
--                       old generation's work and starting point.
--
-- project_baselines (0045) allowed ONE snapshot per (tenant, project), so a
-- replaced repo either kept the old repo's snapshot as its starting point or
-- had none. It gains a generation and project_id, and its key becomes
-- (tenant_id, project, generation). Existing rows are generation 1. Old
-- readers that select by (tenant_id, project) still find exactly one row
-- until a generation is added, which nothing does yet.
--
-- Additive and idempotent. tenant_projects is web-bootstrapped, so it is
-- guarded with to_regclass (0026, 0055 precedent).

DO $$
BEGIN
    IF to_regclass('public.tenant_projects') IS NOT NULL THEN
        -- A volatile default fills every existing row with its own uuid.
        ALTER TABLE tenant_projects
            ADD COLUMN IF NOT EXISTS project_id UUID NOT NULL DEFAULT gen_random_uuid();
        ALTER TABLE tenant_projects
            ADD COLUMN IF NOT EXISTS startup_mode TEXT NOT NULL DEFAULT 'legacy';
        ALTER TABLE tenant_projects
            ADD COLUMN IF NOT EXISTS current_generation INTEGER NOT NULL DEFAULT 1;
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = 'tenant_projects_startup_mode_check'
        ) THEN
            ALTER TABLE tenant_projects ADD CONSTRAINT tenant_projects_startup_mode_check
                CHECK (startup_mode IN ('legacy', 'beta'));
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = 'tenant_projects_generation_check'
        ) THEN
            ALTER TABLE tenant_projects ADD CONSTRAINT tenant_projects_generation_check
                CHECK (current_generation >= 1);
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = 'tenant_projects_project_id_key'
        ) THEN
            -- The composite FK target for every startup and intelligence table.
            ALTER TABLE tenant_projects ADD CONSTRAINT tenant_projects_project_id_key
                UNIQUE (tenant_id, project_id);
        END IF;
    END IF;

    IF to_regclass('public.project_baselines') IS NOT NULL THEN
        ALTER TABLE project_baselines
            ADD COLUMN IF NOT EXISTS generation INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE project_baselines ADD COLUMN IF NOT EXISTS project_id UUID;
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = 'project_baselines_generation_check'
        ) THEN
            ALTER TABLE project_baselines ADD CONSTRAINT project_baselines_generation_check
                CHECK (generation >= 1);
        END IF;
        -- Re-key from (tenant_id, project) to (tenant_id, project, generation).
        IF EXISTS (
            SELECT 1
            FROM pg_constraint c
            WHERE c.conrelid = 'public.project_baselines'::regclass
              AND c.contype = 'p'
              AND array_length(c.conkey, 1) = 2
        ) THEN
            ALTER TABLE project_baselines DROP CONSTRAINT project_baselines_pkey;
            ALTER TABLE project_baselines
                ADD CONSTRAINT project_baselines_pkey PRIMARY KEY (tenant_id, project, generation);
        END IF;
    END IF;

    IF to_regclass('public.tenant_projects') IS NOT NULL
       AND to_regclass('public.project_baselines') IS NOT NULL THEN
        UPDATE project_baselines b
        SET project_id = tp.project_id
        FROM tenant_projects tp
        WHERE b.project_id IS NULL
          AND tp.tenant_id = b.tenant_id
          AND tp.project = b.project;
    END IF;
END
$$;
