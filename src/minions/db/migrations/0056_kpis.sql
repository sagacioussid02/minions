-- Leadership KPIs (openspec leadership-kpis task 2). Additive and idempotent.
--   project_kpis     which KPIs a project tracks: label, unit, direction, target.
--   kpi_values       one measurement per KPI per day; NULL value = not measured.
--   kpi_computed     when a project's KPIs were last computed (freshness).

CREATE TABLE IF NOT EXISTS project_kpis (
    tenant_id   UUID NOT NULL,
    project     TEXT NOT NULL,
    key         TEXT NOT NULL CHECK (key <> ''),
    kind        TEXT NOT NULL CHECK (kind IN ('technical', 'outcome')),
    label       TEXT NOT NULL,
    unit        TEXT NOT NULL,
    good        TEXT NOT NULL CHECK (good IN ('up', 'down')),
    target      DOUBLE PRECISION,
    set_by      TEXT NOT NULL,
    source      TEXT NOT NULL CHECK (source IN ('computed', 'owner_reported')),
    active      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, project, key)
);

CREATE TABLE IF NOT EXISTS kpi_values (
    tenant_id    UUID NOT NULL,
    project      TEXT NOT NULL,
    key          TEXT NOT NULL,
    day          DATE NOT NULL,
    value        DOUBLE PRECISION,
    samples      INTEGER NOT NULL DEFAULT 0,
    reason       TEXT,
    evidence     JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(evidence) = 'array'),
    computed_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, project, key, day)
);

CREATE TABLE IF NOT EXISTS kpi_computed (
    tenant_id    UUID NOT NULL,
    project      TEXT NOT NULL,
    computed_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, project)
);

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['project_kpis', 'kpi_values', 'kpi_computed'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = t AND policyname = 'tenant_isolation') THEN
            EXECUTE format(
                'CREATE POLICY tenant_isolation ON %I '
                'USING (tenant_id = COALESCE(NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid, tenant_id)) '
                'WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid, tenant_id))',
                t);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
            EXECUTE format('GRANT SELECT, INSERT, UPDATE ON %I TO minions_app', t);
        END IF;
    END LOOP;
END
$$;
