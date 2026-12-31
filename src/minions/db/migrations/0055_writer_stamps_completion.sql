-- Writer stamps, completed (One Source of Truth PR 5 task 10, design D3).
--
-- PR 1 stamped runs (0051) and jobs (0052). This migration extends the
-- same three columns — writer_fleet / writer_commit / writer_db — to
-- every remaining attributable write surface: decisions (web/API
-- decisions), tenant_projects (provisioning), tenants (provisioning),
-- cost_log (billing), site_health_samples (site-health writes).
-- Operator writes through these tables carry the stamp of the process
-- that wrote them; a write without a stamp is attributable to the
-- pre-stamp era, never silently to nobody.
--
-- Additive and idempotent. Tables not created by this repo's
-- migrations (tenants, tenant_projects are web-bootstrapped) are
-- guarded with to_regclass, following migration 0026's precedent.

DO $$
BEGIN
    IF to_regclass('public.decisions') IS NOT NULL THEN
        ALTER TABLE decisions ADD COLUMN IF NOT EXISTS writer_fleet TEXT;
        ALTER TABLE decisions ADD COLUMN IF NOT EXISTS writer_commit TEXT;
        ALTER TABLE decisions ADD COLUMN IF NOT EXISTS writer_db TEXT;
    END IF;
    IF to_regclass('public.tenant_projects') IS NOT NULL THEN
        ALTER TABLE tenant_projects ADD COLUMN IF NOT EXISTS writer_fleet TEXT;
        ALTER TABLE tenant_projects ADD COLUMN IF NOT EXISTS writer_commit TEXT;
        ALTER TABLE tenant_projects ADD COLUMN IF NOT EXISTS writer_db TEXT;
    END IF;
    IF to_regclass('public.tenants') IS NOT NULL THEN
        ALTER TABLE tenants ADD COLUMN IF NOT EXISTS writer_fleet TEXT;
        ALTER TABLE tenants ADD COLUMN IF NOT EXISTS writer_commit TEXT;
        ALTER TABLE tenants ADD COLUMN IF NOT EXISTS writer_db TEXT;
    END IF;
    IF to_regclass('public.tenant_onboarding') IS NOT NULL THEN
        ALTER TABLE tenant_onboarding ADD COLUMN IF NOT EXISTS writer_fleet TEXT;
        ALTER TABLE tenant_onboarding ADD COLUMN IF NOT EXISTS writer_commit TEXT;
        ALTER TABLE tenant_onboarding ADD COLUMN IF NOT EXISTS writer_db TEXT;
    END IF;
    IF to_regclass('public.cost_log') IS NOT NULL THEN
        ALTER TABLE cost_log ADD COLUMN IF NOT EXISTS writer_fleet TEXT;
        ALTER TABLE cost_log ADD COLUMN IF NOT EXISTS writer_commit TEXT;
        ALTER TABLE cost_log ADD COLUMN IF NOT EXISTS writer_db TEXT;
    END IF;
    IF to_regclass('public.site_health_samples') IS NOT NULL THEN
        ALTER TABLE site_health_samples ADD COLUMN IF NOT EXISTS writer_fleet TEXT;
        ALTER TABLE site_health_samples ADD COLUMN IF NOT EXISTS writer_commit TEXT;
        ALTER TABLE site_health_samples ADD COLUMN IF NOT EXISTS writer_db TEXT;
    END IF;
END $$;
