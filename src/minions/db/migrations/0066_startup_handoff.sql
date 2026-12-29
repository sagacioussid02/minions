-- Beta startup lifecycle, task 6: the Alpha hand-off contract
-- (openspec/changes/beta-startup-lifecycle, S-3 "Alpha hand-off contract").
--
--   startup_handoff   one row per (tenant, project_id, generation, type):
--                     what Beta hands Alpha (baseline, SHA or 'empty',
--                     verified domains, gaps, owner and settings revisions,
--                     correlation id), then the consumer's acknowledgement
--                     receipt and, later, its close receipt with one
--                     disposition (proved, owner_held, partial, blocked).
--
-- Additive and idempotent: one new table, no existing row changes. Nothing
-- writes it until enrollment is turned on (task 7). A fake consumer's
-- receipts carry consumer = 'fake' and are accepted only in test enrollment.

CREATE TABLE IF NOT EXISTS startup_handoff (
    id                 UUID PRIMARY KEY,
    tenant_id          UUID NOT NULL,
    project_id         UUID NOT NULL,
    generation         INTEGER NOT NULL CHECK (generation >= 1),
    type               TEXT NOT NULL CHECK (type IN ('alpha.v1')),
    version            INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    mode               TEXT NOT NULL CHECK (mode IN ('full', 'verify_gaps',
                                                     'direction_readonly')),
    baseline_ref       TEXT,
    repo_sha           TEXT NOT NULL,
    verified_domains   JSONB NOT NULL DEFAULT '[]'::jsonb,
    gaps               JSONB NOT NULL DEFAULT '[]'::jsonb,
    owner_revision     TEXT,
    settings_revision  TEXT,
    correlation_id     UUID NOT NULL,
    status             TEXT NOT NULL DEFAULT 'pending'
                           CHECK (status IN ('pending', 'acknowledged', 'closed', 'blocked')),
    consumer           TEXT CHECK (consumer IN ('alpha', 'fake')),
    ack_receipt        JSONB,
    acknowledged_at    TIMESTAMPTZ,
    disposition        TEXT CHECK (disposition IN ('proved', 'owner_held', 'partial',
                                                   'blocked')),
    close_receipt      JSONB,
    closed_at          TIMESTAMPTZ,
    blocked_reason     TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT startup_handoff_one_per_generation
        UNIQUE (tenant_id, project_id, generation, type),
    CONSTRAINT startup_handoff_record_fk
        FOREIGN KEY (tenant_id, project_id, generation)
        REFERENCES project_startup (tenant_id, project_id, generation),
    -- A blocked hand-off always says why.
    CONSTRAINT startup_handoff_blocked_has_reason
        CHECK (status <> 'blocked' OR blocked_reason IS NOT NULL),
    -- A closed hand-off always has its disposition and receipt.
    CONSTRAINT startup_handoff_closed_has_disposition
        CHECK (status <> 'closed' OR (disposition IS NOT NULL AND close_receipt IS NOT NULL))
);

ALTER TABLE startup_handoff ENABLE ROW LEVEL SECURITY;
ALTER TABLE startup_handoff FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'startup_handoff' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON startup_handoff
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
        GRANT SELECT, INSERT, UPDATE ON startup_handoff TO minions_app;
    END IF;
END
$$;
