-- Project settings (openspec project-settings, task 0).
--   project_settings          one row per project: what the crew may do without
--                             the owner (merges, sprint plans, direction, issues,
--                             consent). Validated by settings/model.py.
--   project_settings_changes  every change: who, when, which path, before/after
--
-- Updates are compare-and-set on version. A missing row is never read as
-- "allowed": the check treats it as owner_only.
--
-- Additive and idempotent. Apply before deploying code that writes these.

CREATE TABLE IF NOT EXISTS project_settings (
    tenant_id   UUID NOT NULL,
    project     TEXT NOT NULL,
    version     INTEGER NOT NULL CHECK (version >= 1),
    settings    JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by  TEXT NOT NULL CHECK (updated_by <> ''),
    PRIMARY KEY (tenant_id, project),
    CONSTRAINT project_settings_is_object CHECK (jsonb_typeof(settings) = 'object')
);

CREATE TABLE IF NOT EXISTS project_settings_changes (
    id         BIGSERIAL PRIMARY KEY,
    tenant_id  UUID NOT NULL,
    project    TEXT NOT NULL,
    version    INTEGER NOT NULL CHECK (version >= 1),
    at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    by         TEXT NOT NULL CHECK (by <> ''),
    path       TEXT NOT NULL CHECK (path <> ''),
    before     JSONB,
    after      JSONB
);

CREATE INDEX IF NOT EXISTS project_settings_changes_project_idx
    ON project_settings_changes (tenant_id, project, at DESC);

ALTER TABLE project_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_settings FORCE ROW LEVEL SECURITY;
ALTER TABLE project_settings_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_settings_changes FORCE ROW LEVEL SECURITY;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['project_settings', 'project_settings_changes'] LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE tablename = t AND policyname = 'tenant_isolation'
        ) THEN
            EXECUTE format(
                'CREATE POLICY tenant_isolation ON %I '
                'USING (tenant_id = COALESCE('
                'NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid, tenant_id)) '
                'WITH CHECK (tenant_id = COALESCE('
                'NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid, tenant_id))',
                t
            );
        END IF;
    END LOOP;
END
$$;

-- The change history is append-only for the app: no UPDATE or DELETE.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE ON project_settings TO minions_app;
        GRANT SELECT, INSERT ON project_settings_changes TO minions_app;
        GRANT USAGE, SELECT ON SEQUENCE project_settings_changes_id_seq TO minions_app;
    END IF;
END
$$;
