-- The NOBYPASSRLS role that tenant-scoped connections switch into (#224).
--
-- minions.db.connection.connect() runs `SET LOCAL ROLE minions_app` inside a
-- tenant_scope, so the tenant_isolation RLS policies apply. Before this, the
-- login role (BYPASSRLS on Neon) read every tenant's rows inside a "tenant"
-- scope, and a tenant's scrum died on founder rows it should never have seen.
--
-- Production already has this role and its grants (org repo migration
-- 0015_tenant_rls); this file makes fresh installs of this repo match. Every
-- step is idempotent. Steps that need privileges a database may not grant
-- are skipped with a NOTICE rather than failing the migration run.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        CREATE ROLE minions_app NOLOGIN NOBYPASSRLS;
    END IF;
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'cannot create role minions_app: %', SQLERRM;
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        RETURN;
    END IF;
    GRANT USAGE ON SCHEMA public TO minions_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO minions_app;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO minions_app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO minions_app;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
        GRANT USAGE, SELECT ON SEQUENCES TO minions_app;
    -- The login role must be able to SET ROLE into it (on Postgres 16+ a
    -- role's creator isn't automatically allowed to). Re-granting an existing
    -- membership is a no-op.
    EXECUTE format('GRANT minions_app TO %I', current_user);
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'cannot finish minions_app grants: %', SQLERRM;
END
$$;
