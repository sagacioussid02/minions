-- Incidents: the org notices its own failures (openspec self-healing-ops D3).
--
-- incidents holds no customer data: its summary is redacted when the
-- incident opens, and it's the only table an incident's public issue is
-- built from. Everything about tenants lives in incident_impacts, behind the
-- usual tenant RLS.
--
-- Idempotent: safe to apply more than once.

CREATE TABLE IF NOT EXISTS incidents (
    id            UUID PRIMARY KEY,
    signature     TEXT NOT NULL,                       -- the key the incident opened on
    signatures    TEXT[] NOT NULL DEFAULT '{}',        -- linked signatures (D2)
    summary       TEXT NOT NULL,                       -- redacted; safe to publish
    severity      TEXT NOT NULL CHECK (severity IN ('medium', 'high', 'critical')),
    status        TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'diagnosing', 'fix_proposed', 'resolved')),
    regression    BOOLEAN NOT NULL DEFAULT FALSE,
    first_seen    TIMESTAMPTZ NOT NULL,
    last_seen     TIMESTAMPTZ NOT NULL,
    occurrences   INT NOT NULL DEFAULT 0,
    issue_number  INT,
    fix_pr        TEXT,
    lesson_id     UUID,
    resolved_at   TIMESTAMPTZ,
    resolution    TEXT CHECK (resolution IN ('fixed', 'stopped_occurring')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- One open incident per signature (the sweep also holds an advisory lock).
CREATE UNIQUE INDEX IF NOT EXISTS incidents_open_signature_idx
    ON incidents (signature) WHERE status <> 'resolved';
CREATE INDEX IF NOT EXISTS incidents_recent_idx ON incidents (status, resolved_at);

CREATE TABLE IF NOT EXISTS incident_impacts (
    incident_id   UUID NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    tenant_id     UUID NOT NULL,
    project       TEXT NOT NULL DEFAULT '',
    kind          TEXT NOT NULL,
    job_ids       UUID[] NOT NULL DEFAULT '{}',
    sample_error  TEXT NOT NULL DEFAULT '',            -- raw, private
    first_seen    TIMESTAMPTZ NOT NULL,
    last_seen     TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (incident_id, tenant_id, project, kind)
);

CREATE INDEX IF NOT EXISTS incident_impacts_tenant_idx ON incident_impacts (tenant_id);

-- Tenant data: same isolation as every other tenant table.
ALTER TABLE incident_impacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE incident_impacts FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'incident_impacts' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON incident_impacts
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
        GRANT SELECT, INSERT, UPDATE, DELETE ON incidents, incident_impacts TO minions_app;
    END IF;
END
$$;
