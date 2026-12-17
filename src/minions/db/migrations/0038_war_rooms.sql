-- War Room mode (openspec war-room-mode D1, issue #178).
--
-- One row per declaration: the owner's one-line outcome on one project, with
-- a time box. Live means status = 'active' AND ends_at > now(), so an expired
-- time box needs no sweep to stop the war room. v1 allows one active war
-- room per tenant (partial unique index).
--
-- Idempotent: safe to apply more than once.

CREATE TABLE IF NOT EXISTS war_rooms (
    id           UUID PRIMARY KEY,
    tenant_id    UUID NOT NULL,
    project      TEXT NOT NULL,
    outcome      TEXT NOT NULL CHECK (length(btrim(outcome)) > 0),
    ends_at      TIMESTAMPTZ NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'ended')),
    declared_by  TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at     TIMESTAMPTZ,
    end_reason   TEXT,
    CHECK (ends_at > created_at)
);

CREATE UNIQUE INDEX IF NOT EXISTS war_rooms_one_active_per_tenant
    ON war_rooms (tenant_id) WHERE status = 'active';

CREATE INDEX IF NOT EXISTS war_rooms_tenant_recent_idx
    ON war_rooms (tenant_id, created_at DESC);

ALTER TABLE war_rooms ENABLE ROW LEVEL SECURITY;
ALTER TABLE war_rooms FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies WHERE tablename = 'war_rooms' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON war_rooms
            USING (
                tenant_id = COALESCE(
                    NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id
                )
            )
            WITH CHECK (
                tenant_id = COALESCE(
                    NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id
                )
            );
    END IF;
END
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON war_rooms TO minions_app;
    END IF;
END
$$;
