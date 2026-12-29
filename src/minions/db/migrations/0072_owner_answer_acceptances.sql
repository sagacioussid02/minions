-- #779 A2b1: dark append-only command acceptances, NOT effect receipts.
-- No legacy backfill, question-row alteration, live writer or activation.
-- A2b2 must bind at actual filing and atomically project/fence legacy writers
-- before any endpoint or consumer can use these tables.
CREATE TABLE IF NOT EXISTS owner_answer_bindings (
    tenant_id UUID NOT NULL,
    question_id UUID NOT NULL,
    project_id UUID NOT NULL,
    generation INTEGER NOT NULL CHECK (generation >= 1),
    repo TEXT NOT NULL CHECK (repo ~ '^[a-z0-9_.-]+/[a-z0-9_.-]+$'),
    initial_revision TEXT NOT NULL CHECK (initial_revision ~ '^[0-9a-f]{64}$'),
    binding JSONB NOT NULL,
    PRIMARY KEY (tenant_id, question_id),
    CONSTRAINT owner_answer_binding_identity CHECK ((
        jsonb_typeof(binding) = 'object'
        AND binding->>'tenant_id' = tenant_id::text
        AND binding->>'question_id' = question_id::text
        AND binding->>'project_id' = project_id::text
        AND binding->>'generation' = generation::text
        AND binding->>'repo' = repo
    ) IS TRUE)
);
CREATE TABLE IF NOT EXISTS owner_answer_acceptances (
    tenant_id UUID NOT NULL,
    question_id UUID NOT NULL,
    version INTEGER NOT NULL CHECK (version BETWEEN 1 AND 3),
    revision TEXT NOT NULL CHECK (revision ~ '^[0-9a-f]{64}$'),
    previous_revision TEXT NOT NULL CHECK (previous_revision ~ '^[0-9a-f]{64}$'),
    logical_id TEXT NOT NULL CHECK (logical_id ~ '^[0-9a-f]{64}$'),
    accepted_at TIMESTAMPTZ NOT NULL,
    receipt JSONB NOT NULL,
    PRIMARY KEY (tenant_id, question_id, version),
    UNIQUE (tenant_id, question_id, logical_id),
    UNIQUE (tenant_id, question_id, revision),
    FOREIGN KEY (tenant_id, question_id)
        REFERENCES owner_answer_bindings (tenant_id, question_id),
    CONSTRAINT owner_answer_acceptance_identity CHECK ((
        jsonb_typeof(receipt) = 'object'
        AND receipt->'binding'->>'tenant_id' = tenant_id::text
        AND receipt->'binding'->>'question_id' = question_id::text
        AND receipt->>'version' = version::text
        AND receipt->>'previous_version' = (version - 1)::text
        AND receipt->>'followups' = (version - 1)::text
        AND receipt->>'revision' = revision
        AND receipt->>'previous_revision' = previous_revision
        AND receipt->>'logical_id' = logical_id
        AND (receipt->>'accepted_at')::timestamptz = accepted_at
        AND (version < 3 OR receipt->>'kind' IN ('answer', 'reply'))
    ) IS TRUE)
);
-- Strict tenant scope: an absent/empty GUC does not grant all rows.
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['owner_answer_bindings', 'owner_answer_acceptances'] LOOP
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
