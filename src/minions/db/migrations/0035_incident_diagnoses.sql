-- On-call diagnosis of incidents (openspec self-healing-ops D5).
--
-- One row per diagnosed incident, kept apart from `incidents` so neither the
-- sweep's saves nor the issue publisher's can overwrite a diagnosis. `result`
-- is private (written from raw, customer-identifying evidence); only its
-- redacted form is ever posted, and posted_at records that it was.
--
-- cost_usd is the worst-case reservation made before each LLM call, so the
-- per-incident and daily caps can never be overrun by an estimate error.
--
-- Idempotent: safe to apply more than once.

CREATE TABLE IF NOT EXISTS incident_diagnoses (
    incident_id   UUID PRIMARY KEY REFERENCES incidents (id) ON DELETE CASCADE,
    state         TEXT NOT NULL
                  CHECK (state IN ('running', 'done', 'needs_human', 'failed')),
    attempts      INT NOT NULL DEFAULT 0,
    cost_usd      NUMERIC(10, 4) NOT NULL DEFAULT 0,
    started_at    TIMESTAMPTZ NOT NULL,
    finished_at   TIMESTAMPTZ,
    result        JSONB,                               -- private
    error         TEXT,                                -- private
    posted_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS incident_diagnoses_started_idx ON incident_diagnoses (started_at);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON incident_diagnoses TO minions_app;
    END IF;
END
$$;
