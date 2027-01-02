-- team-resilience (#846) Stage 1: concerns and their observation receipts.
-- Additive and append-only; no existing table is altered. One row per cause
-- (concern_id is a canonical digest of tenant, project, repo, cause key and
-- episode), and one idempotent receipt per observation (receipt_id is a
-- canonical digest of the concern and the sorted, unique evidence). Nothing acts on
-- these rows in Stage 1 (observe only).
-- RLS is strict like 0072-0076: an absent or empty app.tenant_id GUC sees no
-- rows. The app role may SELECT and INSERT only.

-- Text is canonical at the persistence boundary, as the Python store makes
-- it: non-empty, with no leading or trailing whitespace of any kind (tabs
-- and newlines included). Evidence holds at least one such id, no NULL, no
-- duplicate, in byte (C collation) order, which is Python's sort order for
-- UTF-8, so one observation has exactly one stored form.
CREATE OR REPLACE FUNCTION resilience_text_ok(t text) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $fn$
    SELECT t <> '' AND t !~ '(^\s|\s$)'
$fn$;

CREATE OR REPLACE FUNCTION resilience_evidence_ok(ids text[]) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $fn$
    SELECT cardinality(ids) >= 1
       AND NOT EXISTS (
           SELECT 1 FROM unnest(ids) e WHERE e IS NULL OR NOT resilience_text_ok(e)
       )
       AND ids = ARRAY(SELECT DISTINCT e COLLATE "C" AS e FROM unnest(ids) e ORDER BY 1)
$fn$;

CREATE TABLE IF NOT EXISTS resilience_concerns (
    tenant_id   UUID NOT NULL,
    concern_id  TEXT NOT NULL CHECK (concern_id ~ '^[0-9a-f]{32}$'),
    project_id  TEXT NOT NULL CHECK (resilience_text_ok(project_id)),
    repo_id     TEXT CHECK (repo_id IS NULL OR resilience_text_ok(repo_id)),  -- NULL = project-level
    cause_key   TEXT NOT NULL CHECK (resilience_text_ok(cause_key)),
    episode     INTEGER NOT NULL DEFAULT 1 CHECK (episode >= 1),
    opened_at   TIMESTAMPTZ NOT NULL,
    -- concern_id is a canonical digest of (tenant, project, repo, cause,
    -- episode); the store reads each row back and compares its identity.
    PRIMARY KEY (tenant_id, concern_id),
    -- one concern per logical cause and episode, the project-level (NULL
    -- repo) cause included: two ids for one cause are refused by the DB
    CONSTRAINT resilience_concerns_logical
        UNIQUE NULLS NOT DISTINCT (tenant_id, project_id, repo_id, cause_key, episode)
);

CREATE TABLE IF NOT EXISTS resilience_observations (
    tenant_id    UUID NOT NULL,
    receipt_id   TEXT NOT NULL CHECK (receipt_id ~ '^[0-9a-f]{32}$'),
    concern_id   TEXT NOT NULL,
    detector     TEXT NOT NULL CHECK (detector IN ('no_progress', 'same_failure',
                     'correlated_failure', 'said_vs_did', 'unconsumed_owner_input', 'churn')),
    label        TEXT NOT NULL,
    reason       TEXT NOT NULL,
    items        TEXT[] NOT NULL DEFAULT '{}',
    evidence     TEXT[] NOT NULL CHECK (resilience_evidence_ok(evidence)),
    observed_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, receipt_id),
    -- one receipt per observation: the same concern, detector and canonical
    -- evidence under a second receipt id is refused by the database
    CONSTRAINT resilience_observations_logical UNIQUE (tenant_id, concern_id, detector, evidence),
    CONSTRAINT resilience_observations_concern FOREIGN KEY (tenant_id, concern_id)
        REFERENCES resilience_concerns (tenant_id, concern_id)
);

CREATE INDEX IF NOT EXISTS resilience_observations_by_concern
    ON resilience_observations (tenant_id, concern_id, observed_at);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['resilience_concerns', 'resilience_observations'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE schemaname = current_schema()
            AND tablename = t AND policyname = 'tenant_isolation'
        ) THEN
            EXECUTE format(
                'CREATE POLICY tenant_isolation ON %I USING (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid)', t);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
            EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON %I FROM minions_app', t);
            EXECUTE format('GRANT SELECT, INSERT ON %I TO minions_app', t);
        END IF;
    END LOOP;
END
$$;
