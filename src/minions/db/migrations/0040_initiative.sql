-- Crew initiative (openspec crew-initiative, issue #337).
--
-- initiative_items: one row per proposal the crew filed (or dropped/deferred),
-- tracked to its outcome so the crew answers for what it started. While an
-- item is open its signature is held: the same signal is not proposed twice
-- (partial unique index).
--
-- initiative_pauses: initiative stopped on a project, by a revert or a merge
-- freeze traced to an initiative PR, until the owner resumes it.
--
-- Idempotent: safe to apply more than once.

CREATE TABLE IF NOT EXISTS initiative_items (
    id             UUID PRIMARY KEY,
    tenant_id      UUID NOT NULL,
    project        TEXT NOT NULL,
    signature      TEXT NOT NULL,
    source         TEXT NOT NULL,
    kind           TEXT NOT NULL
                   CHECK (kind IN ('feature', 'bug', 'tech_debt', 'docs', 'ops', 'chore')),
    tier           TEXT NOT NULL CHECK (tier IN ('auto', 'default_yes', 'owner')),
    score          REAL NOT NULL DEFAULT 0 CHECK (score >= 0 AND score <= 1),
    title          TEXT NOT NULL CHECK (length(btrim(title)) > 0),
    proposer_role  TEXT NOT NULL,
    delegate_role  TEXT,
    evidence       JSONB NOT NULL DEFAULT '[]'::jsonb,
    state          TEXT NOT NULL DEFAULT 'proposed' CHECK (state IN (
                       'proposed', 'started', 'pr_open', 'merged', 'closed_by_owner',
                       'reverted', 'dropped', 'deferred')),
    reason         TEXT,
    decision_id    TEXT,
    issue_ref      TEXT,
    pr_url         TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at    TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS initiative_items_one_open_signature
    ON initiative_items (tenant_id, project, signature)
    WHERE state IN ('proposed', 'started', 'pr_open');

CREATE INDEX IF NOT EXISTS initiative_items_project_recent_idx
    ON initiative_items (tenant_id, project, created_at DESC);

CREATE TABLE IF NOT EXISTS initiative_pauses (
    tenant_id  UUID NOT NULL,
    project    TEXT NOT NULL,
    reason     TEXT NOT NULL,
    paused_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, project)
);

ALTER TABLE initiative_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE initiative_items FORCE ROW LEVEL SECURITY;
ALTER TABLE initiative_pauses ENABLE ROW LEVEL SECURITY;
ALTER TABLE initiative_pauses FORCE ROW LEVEL SECURITY;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['initiative_items', 'initiative_pauses'] LOOP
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

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON initiative_items TO minions_app;
        GRANT SELECT, INSERT, UPDATE, DELETE ON initiative_pauses TO minions_app;
    END IF;
END
$$;
