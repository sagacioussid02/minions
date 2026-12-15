-- File every engineer run under its decision's tenant.
--
-- A sync that ran without a tenant scope (the org repo's daily PR-status
-- sync) rebuilt a missing run record for a tenant decision and stamped it
-- with the founder tenant. Once tenant jobs became RLS-isolated (#224),
-- the tenant's own PR sync could no longer see that row, tried to rebuild
-- it, and hit the hidden row's primary key: "new row violates row-level
-- security policy" on every hourly sync.
--
-- Re-stamp each run with its decision's tenant: the column (which RLS
-- checks) and the payload's tenant_id (which the Python store reads; it is
-- null for the founder, like the decision's). Idempotent; touches only rows
-- that disagree with their decision.

UPDATE engineer_runs er
SET tenant_id = d.tenant_id,
    payload = er.payload || jsonb_build_object('tenant_id', d.payload->'tenant_id')
FROM decisions d
WHERE d.id::text = er.decision_id
  AND (
      er.tenant_id IS DISTINCT FROM d.tenant_id
      OR (er.payload->'tenant_id') IS DISTINCT FROM (d.payload->'tenant_id')
  );
