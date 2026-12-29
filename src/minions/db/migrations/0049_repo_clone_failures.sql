-- #518: per-(tenant, project) clone-failure state for the planning sweep.
-- One row per project whose repo cannot be read: the consecutive failure
-- count, the last error's signature (the dedup key — identical repeats
-- record nothing new), and when planning may try the clone again
-- (cooldown doubling 1h → 24h). A successful read deletes the row.
--
-- tenant_id is TEXT, not UUID: the Python layer keys this state by the
-- resolved tenant string (runs.api.resolve_tenant — a UUID for tenants,
-- the founder id for the founder), and the state is an operational gate,
-- not a record the console reads across tenants.
--
-- Additive and idempotent. Apply before deploying code that writes it.

CREATE TABLE IF NOT EXISTS repo_clone_failures (
    tenant_id       TEXT NOT NULL,
    project         TEXT NOT NULL,
    failures        INTEGER NOT NULL,
    error_signature TEXT NOT NULL,
    last_error      TEXT NOT NULL,
    first_failed_at TIMESTAMPTZ NOT NULL,
    last_failed_at  TIMESTAMPTZ NOT NULL,
    next_attempt_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, project)
);

ALTER TABLE repo_clone_failures ENABLE ROW LEVEL SECURITY;
ALTER TABLE repo_clone_failures FORCE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies WHERE tablename = 'repo_clone_failures' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON repo_clone_failures
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), ''), tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), ''), tenant_id));
    END IF;
END
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON repo_clone_failures TO minions_app;
    END IF;
END
$$;
