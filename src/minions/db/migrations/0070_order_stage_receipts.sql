-- throughput-value T-1b (#751): typed order stage receipts, additive and
-- append-only. One row per (tenant, idempotency key); the key is the event's
-- own identity for one order (order, kind, reference, status, source time),
-- so a repeated observation writes once and a new status or retry writes a
-- new row. source_time is the event's own time; observed_at is when this
-- system saw it and is never an event time. No existing table is altered.
-- RLS follows 0068. The app role may SELECT and INSERT only: the UPDATE,
-- DELETE and TRUNCATE that 0028's default privileges hand every new table
-- are revoked on this one, so nothing rewrites or removes a receipt.

CREATE TABLE IF NOT EXISTS order_stage_receipts (
    id                 UUID PRIMARY KEY,
    tenant_id          UUID NOT NULL,
    -- The canonical project (tenant_projects.project_id); project is only
    -- the display name at the time and is not part of the identity.
    project_id         UUID NOT NULL,
    project            TEXT NOT NULL,
    generation         INTEGER NOT NULL CHECK (generation >= 1),
    decision_id        TEXT NOT NULL,
    approved_revision  TEXT NOT NULL,
    order_id           TEXT NOT NULL,
    order_revision     TEXT NOT NULL,
    attempt_id         TEXT,
    repo               TEXT NOT NULL,
    pr_number          INTEGER CHECK (pr_number IS NULL OR pr_number >= 1),
    head_sha           TEXT,
    merge_sha          TEXT,
    environment        TEXT,
    kind               TEXT NOT NULL CHECK (kind IN (
                           'approved', 'claimed', 'attempt_started', 'attempt_finished',
                           'pr_opened', 'review_ready', 'merged', 'deployed')),
    status             TEXT NOT NULL,
    source_time        TIMESTAMPTZ NOT NULL,
    observed_at        TIMESTAMPTZ NOT NULL,
    source             TEXT NOT NULL CHECK (source IN (
                           'approval', 'job_table', 'engineer_run', 'github', 'provider')),
    reference          TEXT NOT NULL,
    idempotency_key    TEXT NOT NULL,
    CONSTRAINT order_stage_receipts_event UNIQUE (tenant_id, idempotency_key),
    -- The structural rules of each kind (the model checks the full shape).
    CONSTRAINT order_stage_receipts_typed CHECK (
        (kind = 'approved' AND source = 'approval' AND status = 'approved'
            AND reference = 'decision:' || decision_id)
        OR (kind = 'claimed' AND source = 'job_table' AND status = 'claimed'
            AND attempt_id IS NOT NULL AND reference LIKE 'job:%')
        OR (kind IN ('attempt_started', 'attempt_finished') AND source = 'engineer_run'
            AND attempt_id IS NOT NULL AND reference = 'attempt:' || attempt_id
            AND ((kind = 'attempt_started' AND status = 'started')
                OR (kind = 'attempt_finished' AND status IN (
                    'pr_opened', 'retryable', 'held_owner', 'owner_action_required',
                    'machinery', 'uncertain', 'duplicate'))))
        OR (kind IN ('pr_opened', 'review_ready', 'merged') AND source = 'github'
            AND pr_number IS NOT NULL AND head_sha IS NOT NULL
            AND (kind <> 'pr_opened' OR attempt_id IS NOT NULL)
            AND reference = repo || '#' || pr_number::text
            AND ((kind = 'pr_opened' AND status = 'opened')
                OR (kind = 'review_ready' AND status = 'ready')
                OR (kind = 'merged' AND status = 'merged' AND merge_sha IS NOT NULL)))
        OR (kind = 'deployed' AND source = 'provider'
            AND merge_sha IS NOT NULL AND environment IS NOT NULL
            AND reference LIKE 'deploy:%'
            AND status IN ('success', 'failure', 'cancelled', 'pending'))
    ),
    CONSTRAINT order_stage_receipts_chronology
        CHECK (source_time <= observed_at + interval '5 minutes')
);
CREATE INDEX IF NOT EXISTS order_stage_receipts_scope
    ON order_stage_receipts (tenant_id, project_id, decision_id);

ALTER TABLE order_stage_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE order_stage_receipts FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'order_stage_receipts' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON order_stage_receipts
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id));
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        -- 0028's default privileges already give minions_app UPDATE and
        -- DELETE on every new table in public; take them back here, on
        -- this table only, so the app role can append and read but never
        -- rewrite or remove a receipt. Re-running is a no-op.
        REVOKE UPDATE, DELETE, TRUNCATE ON order_stage_receipts FROM minions_app;
        GRANT SELECT, INSERT ON order_stage_receipts TO minions_app;
    END IF;
END
$$;
