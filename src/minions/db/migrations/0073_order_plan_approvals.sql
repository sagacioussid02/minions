-- throughput-value T-2 (#751): the immutable approved plan and its
-- authorization epoch, additive and append-only. One row per approval
-- event of a decision's plan: the approved structured plan exactly as
-- approved, its source revision, the orders frozen from it and a fresh
-- epoch. Approvals of one decision are numbered 1, 2, ... and each names
-- the one it supersedes. A revocation is its own append-only row; the
-- current approval is the latest one only while it is not revoked, so an
-- older approval is never resurrected. No existing table is altered and
-- nothing writes these rows yet (dark).
-- Chain integrity in the schema (Dot #786): each row's supersedes must be
-- the epoch of the same decision's previous number (composite FK on the
-- generated previous number), every redundant column must equal the
-- stored record, and a revocation must belong to an approval of the same
-- decision. The store verifies the whole chain on every read as well.
-- RLS is strict like 0072: an absent or empty app.tenant_id GUC sees no
-- rows. The app role may SELECT and INSERT only.

CREATE TABLE IF NOT EXISTS order_plan_approvals (
    tenant_id          UUID NOT NULL,
    decision_id        UUID NOT NULL,
    sequence           INTEGER NOT NULL CHECK (sequence >= 1),
    epoch              UUID NOT NULL,
    approval_event_id  UUID NOT NULL,
    supersedes         UUID,
    previous_sequence  INTEGER GENERATED ALWAYS AS (sequence - 1) STORED,
    project_id         UUID NOT NULL,
    generation         INTEGER NOT NULL CHECK (generation >= 1),
    repo               TEXT NOT NULL CHECK (repo ~ '^[a-z0-9]([a-z0-9-]*[a-z0-9])?/[a-z0-9._-]+$'),
    source_revision    TEXT NOT NULL CHECK (source_revision ~ '^[0-9a-f]{64}$'),
    approved_revision  TEXT NOT NULL CHECK (approved_revision ~ '^[0-9a-f]{64}$'),
    approved_at        TIMESTAMPTZ NOT NULL,
    approved_by        TEXT NOT NULL CHECK (approved_by <> '' AND length(approved_by) <= 256),
    idempotency_key    TEXT NOT NULL CHECK (idempotency_key ~ '^[0-9a-f]{64}$'),
    record             JSONB NOT NULL,
    PRIMARY KEY (tenant_id, decision_id, sequence),
    UNIQUE (tenant_id, epoch),
    UNIQUE (tenant_id, decision_id, epoch),
    UNIQUE (tenant_id, decision_id, sequence, epoch),
    UNIQUE (tenant_id, decision_id, approval_event_id),
    UNIQUE (tenant_id, idempotency_key),
    CONSTRAINT order_plan_approvals_previous FOREIGN KEY
        (tenant_id, decision_id, previous_sequence, supersedes)
        REFERENCES order_plan_approvals (tenant_id, decision_id, sequence, epoch),
    CONSTRAINT order_plan_approvals_chain CHECK ((sequence = 1) = (supersedes IS NULL)),
    CONSTRAINT order_plan_approvals_identity CHECK ((
        jsonb_typeof(record) = 'object'
        AND record->>'epoch' = epoch::text
        AND record->>'approval_event_id' = approval_event_id::text
        AND record->>'sequence' = sequence::text
        AND record->>'supersedes' IS NOT DISTINCT FROM supersedes::text
        AND (record->>'approved_at')::timestamptz = approved_at
        AND record->>'approved_by' = approved_by
        AND record->'scope'->>'tenant_id' = tenant_id::text
        AND record->'scope'->>'decision_id' = decision_id::text
        AND record->'scope'->>'project_id' = project_id::text
        AND record->'scope'->>'generation' = generation::text
        AND record->'scope'->>'repo' = repo
        AND record->>'source_revision' = source_revision
        AND record->>'approved_revision' = approved_revision
        AND record->>'idempotency_key' = idempotency_key
        AND jsonb_typeof(record->'orders') = 'array'
        AND jsonb_array_length(record->'orders') >= 1
    ) IS TRUE)
);

CREATE TABLE IF NOT EXISTS order_plan_revocations (
    tenant_id   UUID NOT NULL,
    decision_id UUID NOT NULL,
    epoch       UUID NOT NULL,
    revoked_at  TIMESTAMPTZ NOT NULL,
    revoked_by  TEXT NOT NULL CHECK (revoked_by <> '' AND length(revoked_by) <= 2000),
    reason      TEXT NOT NULL CHECK (reason <> '' AND length(reason) <= 2000),
    PRIMARY KEY (tenant_id, epoch),
    FOREIGN KEY (tenant_id, decision_id, epoch)
        REFERENCES order_plan_approvals (tenant_id, decision_id, epoch)
);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['order_plan_approvals', 'order_plan_revocations'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE schemaname = current_schema()
            AND tablename = t AND policyname = 'tenant_isolation'
        ) THEN
            EXECUTE format(
                'CREATE POLICY tenant_isolation ON %I USING (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid)', t);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
            EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON %I FROM minions_app', t);
            EXECUTE format('GRANT SELECT, INSERT ON %I TO minions_app', t);
        END IF;
    END LOOP;
END
$$;
