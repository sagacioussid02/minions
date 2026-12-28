-- beta-project-intelligence I-4b / task 5: budget holds.
--
-- A hold is a short reservation of headroom that a caller makes before a
-- paid call: the call's maximum planned cost, against the project's budget.
-- It is never spend. The cost log stays the only record of money spent; a
-- hold only says "this much may be spent soon". While a hold is open or its
-- usage is unknown, every budget check counts what is left of it
-- (amount_usd - consumed_usd) on top of the cost log, so two spenders can't
-- both take the same headroom.
--
-- Lifecycle (one writer path, minions.budget_holds):
--   open     -> reserved; each cost row written under it raises consumed_usd
--               in the same transaction as the cost row.
--   settled  -> the call finished; the rest is released. Counts nothing.
--   unknown  -> the call failed or timed out and its usage could not be
--               established. Still counts in full, until the usage is known
--               or the operator releases it. Holds never expire on their own.
--   released -> the operator released it, with a reason. Counts nothing.
--
-- Purely additive: a new table. Nothing existing is altered.

CREATE TABLE IF NOT EXISTS budget_holds (
    id            UUID PRIMARY KEY,
    tenant_id     UUID NOT NULL,
    project       TEXT NOT NULL CHECK (length(btrim(project)) > 0),
    operation     TEXT NOT NULL CHECK (length(btrim(operation)) > 0),
    amount_usd    DOUBLE PRECISION NOT NULL CHECK (amount_usd > 0),
    consumed_usd  DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK (consumed_usd >= 0),
    status        TEXT NOT NULL DEFAULT 'open'
                      CHECK (status IN ('open', 'settled', 'unknown', 'released')),
    reason        TEXT,
    run_id        TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at     TIMESTAMPTZ,
    -- An unknown or released hold always says why.
    CONSTRAINT budget_holds_reason_when_needed
        CHECK (status NOT IN ('unknown', 'released') OR reason IS NOT NULL),
    -- A settled or released hold always says when.
    CONSTRAINT budget_holds_closed_has_time
        CHECK (status NOT IN ('settled', 'released') OR closed_at IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS budget_holds_live_idx
    ON budget_holds (tenant_id, project)
    WHERE status IN ('open', 'unknown');

ALTER TABLE budget_holds ENABLE ROW LEVEL SECURITY;
ALTER TABLE budget_holds FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'budget_holds' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON budget_holds
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id));
    END IF;
END
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE ON budget_holds TO minions_app;
    END IF;
END
$$;
