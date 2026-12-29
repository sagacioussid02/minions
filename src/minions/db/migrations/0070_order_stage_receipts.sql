-- throughput-value T-1b (#751): typed order stage receipts, additive and
-- append-only. One row per (tenant, idempotency key); the key is the event's
-- own identity for one order (order, kind, reference, status, source time),
-- so a repeated observation writes once and a new status or retry writes a
-- new row. source_time is the event's own time; observed_at is when this
-- system saw it and is never an event time. No existing table is altered;
-- RLS and grants follow 0068 (SELECT and INSERT only: nothing updates or
-- deletes a receipt).

CREATE TABLE IF NOT EXISTS order_stage_receipts (
    id                 UUID PRIMARY KEY,
    tenant_id          UUID NOT NULL,
    project            TEXT NOT NULL,
    generation         INTEGER CHECK (generation IS NULL OR generation >= 1),
    decision_id        TEXT NOT NULL,
    approved_revision  TEXT,
    order_id           TEXT NOT NULL,
    order_revision     TEXT,
    attempt_id         TEXT,
    repo               TEXT,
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
    CONSTRAINT order_stage_receipts_pr CHECK (pr_number IS NULL OR repo IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS order_stage_receipts_scope
    ON order_stage_receipts (tenant_id, project, decision_id);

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
        GRANT SELECT, INSERT ON order_stage_receipts TO minions_app;
    END IF;
END
$$;
