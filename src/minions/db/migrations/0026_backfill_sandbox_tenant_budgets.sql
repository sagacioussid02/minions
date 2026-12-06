-- Restore real weekly/monthly budgets on sandbox tenants onboarded before
-- PR #183 (issue #200).
--
-- Before #183, onboarding overwrote a free-tier tenant's weekly and monthly
-- budgets with the $2 sandbox lifetime cap. HQ then showed "Cap $2/wk", and
-- planning was throttled against a $2 monthly budget. #183 keeps the two
-- apart for new tenants, but rows written earlier still carry
-- weekly = monthly = sandbox cap.
--
-- The owner's original choice was never saved anywhere (the manifest held
-- only the overwritten value, and tenant_onboarding keeps no budgets).
-- Those rows therefore get the onboarding defaults, $25/wk and $100/mo,
-- the same values web/app/api/onboard/projects/route.ts falls back to.
-- sandbox_budget_usd is left as it is: it stays the separate lifetime cap.
--
-- Only rows with the pre-#183 signature, created before the fix shipped,
-- are touched. A budget set on purpose after that date is never
-- overwritten. The guard makes this a no-op on databases without
-- tenant_projects.

DO $$
BEGIN
    IF to_regclass('public.tenant_projects') IS NULL THEN
        RETURN;
    END IF;

    UPDATE tenant_projects
    SET manifest_json = manifest_json
        || jsonb_build_object('weekly_budget_usd', 25, 'monthly_budget_usd', 100)
    WHERE created_at < TIMESTAMPTZ '2026-12-06 00:00:00+00'
      AND (manifest_json->>'sandbox_budget_usd') IS NOT NULL
      AND (manifest_json->>'weekly_budget_usd')::numeric
          = (manifest_json->>'sandbox_budget_usd')::numeric
      AND (manifest_json->>'monthly_budget_usd')::numeric
          = (manifest_json->>'sandbox_budget_usd')::numeric;
END
$$;
