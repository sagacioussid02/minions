-- Beta project intelligence, task 1: records and the starting snapshot
-- (openspec/changes/beta-project-intelligence, I-2).
--
-- Additive: six new tables, no existing row or reader changes. The 0045
-- `project_baselines` snapshot stays as it is; an intelligence baseline links
-- to the snapshot captured for its own generation.
--
-- Every row is immutable except `project_intelligence_current`, the one
-- mutable pointer per (tenant, project_id, generation). Composite keys carry
-- (tenant_id, project_id, generation) on every table, so a row can only
-- reference rows of the same tenant, project and generation.

CREATE TABLE IF NOT EXISTS project_intelligence_baselines (
    id                 UUID NOT NULL,
    tenant_id          UUID NOT NULL,
    project_id         UUID NOT NULL,
    generation         INTEGER NOT NULL CHECK (generation >= 1),
    version            INTEGER NOT NULL CHECK (version >= 1),
    repo_sha           TEXT,
    operation_id       UUID,
    input_fingerprint  TEXT NOT NULL,
    -- The 0045 starting snapshot for this generation, by its key.
    snapshot_project   TEXT,
    sources            JSONB NOT NULL DEFAULT '[]'::jsonb,
    disposition        TEXT NOT NULL CHECK (disposition IN ('verified', 'partial', 'failed')),
    disposition_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
    rubric_version     TEXT,
    coverage           JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (id),
    CONSTRAINT project_intelligence_baselines_scoped UNIQUE (tenant_id, project_id, generation, id),
    CONSTRAINT project_intelligence_baselines_one_version
        UNIQUE (tenant_id, project_id, generation, version)
);

CREATE TABLE IF NOT EXISTS project_intelligence_current (
    tenant_id          UUID NOT NULL,
    project_id         UUID NOT NULL,
    generation         INTEGER NOT NULL CHECK (generation >= 1),
    baseline_id        UUID NOT NULL,
    version            INTEGER NOT NULL,
    input_fingerprint  TEXT NOT NULL,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, project_id, generation),
    CONSTRAINT project_intelligence_current_baseline_fk
        FOREIGN KEY (tenant_id, project_id, generation, baseline_id)
        REFERENCES project_intelligence_baselines (tenant_id, project_id, generation, id)
);

CREATE TABLE IF NOT EXISTS project_intelligence_facts (
    id              UUID NOT NULL,
    baseline_id     UUID NOT NULL,
    tenant_id       UUID NOT NULL,
    project_id      UUID NOT NULL,
    generation      INTEGER NOT NULL,
    domain          TEXT NOT NULL,
    subject         TEXT NOT NULL,
    value           JSONB,
    classification  TEXT NOT NULL CHECK (classification IN
                        ('observed', 'inferred', 'recommendation', 'contested', 'unknown')),
    kind            TEXT NOT NULL CHECK (kind IN ('source_statement', 'corroborated')),
    evidence_type   TEXT NOT NULL,
    locator         JSONB NOT NULL DEFAULT '{}'::jsonb,
    digest          TEXT,
    source_revision TEXT,
    observed_at     TIMESTAMPTZ NOT NULL,
    stale           BOOLEAN NOT NULL DEFAULT FALSE,
    sensitivity     TEXT NOT NULL DEFAULT 'normal' CHECK (sensitivity IN ('normal', 'restricted')),
    PRIMARY KEY (id),
    CONSTRAINT project_intelligence_facts_scoped UNIQUE (tenant_id, project_id, generation, id),
    CONSTRAINT project_intelligence_facts_baseline_fk
        FOREIGN KEY (tenant_id, project_id, generation, baseline_id)
        REFERENCES project_intelligence_baselines (tenant_id, project_id, generation, id)
);
CREATE INDEX IF NOT EXISTS project_intelligence_facts_baseline
    ON project_intelligence_facts (baseline_id);

CREATE TABLE IF NOT EXISTS project_intelligence_adjudications (
    id           UUID PRIMARY KEY,
    tenant_id    UUID NOT NULL,
    project_id   UUID NOT NULL,
    generation   INTEGER NOT NULL,
    fact_id      UUID NOT NULL,
    new_fact_id  UUID,
    by           TEXT NOT NULL,
    reason       TEXT NOT NULL,
    at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT project_intelligence_adjudications_fact_fk
        FOREIGN KEY (tenant_id, project_id, generation, fact_id)
        REFERENCES project_intelligence_facts (tenant_id, project_id, generation, id),
    CONSTRAINT project_intelligence_adjudications_new_fact_fk
        FOREIGN KEY (tenant_id, project_id, generation, new_fact_id)
        REFERENCES project_intelligence_facts (tenant_id, project_id, generation, id)
);

CREATE TABLE IF NOT EXISTS project_intelligence_scores (
    baseline_id     UUID NOT NULL,
    tenant_id       UUID NOT NULL,
    project_id      UUID NOT NULL,
    generation      INTEGER NOT NULL,
    rubric_version  TEXT NOT NULL,
    dimension       TEXT NOT NULL,
    state           TEXT NOT NULL CHECK (state IN ('scored', 'unknown', 'n/a')),
    score           INTEGER CHECK (score BETWEEN 0 AND 4),
    rationale       TEXT NOT NULL DEFAULT '',
    coverage        JSONB NOT NULL DEFAULT '{}'::jsonb,
    CHECK ((state = 'scored') = (score IS NOT NULL)),
    PRIMARY KEY (baseline_id, rubric_version, dimension),
    CONSTRAINT project_intelligence_scores_baseline_fk
        FOREIGN KEY (tenant_id, project_id, generation, baseline_id)
        REFERENCES project_intelligence_baselines (tenant_id, project_id, generation, id)
);

-- Each supporting fact of a score, scoped like everything else.
CREATE TABLE IF NOT EXISTS project_intelligence_score_support (
    baseline_id     UUID NOT NULL,
    rubric_version  TEXT NOT NULL,
    dimension       TEXT NOT NULL,
    tenant_id       UUID NOT NULL,
    project_id      UUID NOT NULL,
    generation      INTEGER NOT NULL,
    fact_id         UUID NOT NULL,
    PRIMARY KEY (baseline_id, rubric_version, dimension, fact_id),
    CONSTRAINT project_intelligence_score_support_score_fk
        FOREIGN KEY (baseline_id, rubric_version, dimension)
        REFERENCES project_intelligence_scores (baseline_id, rubric_version, dimension),
    CONSTRAINT project_intelligence_score_support_fact_fk
        FOREIGN KEY (tenant_id, project_id, generation, fact_id)
        REFERENCES project_intelligence_facts (tenant_id, project_id, generation, id)
);

-- The project must exist, and the starting snapshot must be this
-- generation's own: composite FKs, added where the referenced tables exist.
DO $$
BEGIN
    IF to_regclass('public.tenant_projects') IS NOT NULL
       AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tenant_projects_project_id_key')
       AND NOT EXISTS (
           SELECT 1 FROM pg_constraint WHERE conname = 'project_intelligence_baselines_project_fk'
       )
    THEN
        ALTER TABLE project_intelligence_baselines
            ADD CONSTRAINT project_intelligence_baselines_project_fk
            FOREIGN KEY (tenant_id, project_id)
            REFERENCES tenant_projects (tenant_id, project_id);
    END IF;
    IF to_regclass('public.project_baselines') IS NOT NULL
       AND EXISTS (
           SELECT 1 FROM pg_constraint c
           WHERE c.conrelid = 'public.project_baselines'::regclass
             AND c.contype = 'p' AND array_length(c.conkey, 1) = 3
       )
       AND NOT EXISTS (
           SELECT 1 FROM pg_constraint WHERE conname = 'project_intelligence_baselines_snapshot_fk'
       )
    THEN
        ALTER TABLE project_intelligence_baselines
            ADD CONSTRAINT project_intelligence_baselines_snapshot_fk
            FOREIGN KEY (tenant_id, snapshot_project, generation)
            REFERENCES project_baselines (tenant_id, project, generation);
    END IF;
END
$$;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'project_intelligence_baselines', 'project_intelligence_current',
        'project_intelligence_facts', 'project_intelligence_adjudications',
        'project_intelligence_scores', 'project_intelligence_score_support'
    ] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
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
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
            EXECUTE format('GRANT SELECT, INSERT ON %I TO minions_app', t);
        END IF;
    END LOOP;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        -- The one mutable row.
        GRANT UPDATE ON project_intelligence_current TO minions_app;
    END IF;
END
$$;
