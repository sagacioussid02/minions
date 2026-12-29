-- company-knowledge K-4: two additive tables, the sprint retro written at
-- the terminal close receipt and its append-only addenda. A retro is one row
-- per (tenant, project, generation, decision, window); a 'written' or
-- 'unverified' row is never changed again. An addendum is one row per
-- (retro, source kind, source ref, source revision). No existing table is
-- altered; RLS and grants follow 0068.

CREATE TABLE IF NOT EXISTS knowledge_retros (
    id                    UUID PRIMARY KEY,
    tenant_id             UUID NOT NULL,
    project_id            UUID NOT NULL,
    project               TEXT NOT NULL,
    generation            INTEGER NOT NULL CHECK (generation >= 1),
    decision_id           TEXT NOT NULL,
    window_start          TIMESTAMPTZ NOT NULL,
    terminal_receipt_id   TEXT NOT NULL,
    status                TEXT NOT NULL CHECK (status IN ('written', 'pending', 'unverified')),
    attempts              INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lines                 JSONB NOT NULL DEFAULT '[]'::jsonb,
    lessons               JSONB NOT NULL DEFAULT '[]'::jsonb,
    drift                 JSONB NOT NULL DEFAULT '{}'::jsonb,
    inputs                JSONB NOT NULL DEFAULT '{}'::jsonb,
    owner_answer_revision TEXT,
    last_error            TEXT,
    created_at            TIMESTAMPTZ NOT NULL,
    written_at            TIMESTAMPTZ,
    CONSTRAINT knowledge_retros_window
        UNIQUE (tenant_id, project_id, generation, decision_id, window_start),
    CONSTRAINT knowledge_retros_written_at
        CHECK (status <> 'written' OR written_at IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS knowledge_retros_scope
    ON knowledge_retros (tenant_id, project_id, generation, window_start);

CREATE TABLE IF NOT EXISTS knowledge_retro_addenda (
    id               UUID PRIMARY KEY,
    retro_id         UUID NOT NULL REFERENCES knowledge_retros (id),
    tenant_id        UUID NOT NULL,
    project_id       UUID NOT NULL,
    source_kind      TEXT NOT NULL CHECK (source_kind IN
                         ('owner_answer', 'fulfillment', 'correction')),
    source_ref       TEXT NOT NULL,
    source_revision  TEXT NOT NULL,
    lines            JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL,
    CONSTRAINT knowledge_retro_addenda_source
        UNIQUE (retro_id, source_kind, source_ref, source_revision)
);

ALTER TABLE knowledge_retros ENABLE ROW LEVEL SECURITY;
ALTER TABLE knowledge_retros FORCE ROW LEVEL SECURITY;
ALTER TABLE knowledge_retro_addenda ENABLE ROW LEVEL SECURITY;
ALTER TABLE knowledge_retro_addenda FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'knowledge_retros' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON knowledge_retros
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id));
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'knowledge_retro_addenda' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON knowledge_retro_addenda
            USING (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))
            WITH CHECK (tenant_id = COALESCE(
                NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id));
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE ON knowledge_retros TO minions_app;
        GRANT SELECT, INSERT ON knowledge_retro_addenda TO minions_app;
    END IF;
END
$$;
