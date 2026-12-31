-- Fixes for diagnosed incidents (openspec self-healing-ops D6).
--
-- One row per incident whose diagnosis proposed a fix. The row is written
-- before the fix Decision is sent for approval, so two workers can never
-- propose twice; the Decision itself lives in `decisions` (decision_id).
--
-- state:
--   proposed  waiting for the operator to approve the Decision
--   running   the engineer is writing the fix (a crashed run is retried)
--   opened    a draft PR is open (pr_number); the operator merges it
--   rejected  the operator rejected the Decision
--   declined  not attempted: a protected path, a customer identifier in the
--             output, or the incident resolved first (error says which)
--   no_test   no new test, or the new test already passes on main
--   failed    the test still fails with the fix, or the run errored
--
-- cost_usd is the worst-case reservation made before each LLM call.
-- error is private: it can quote test output.
--
-- Idempotent: safe to apply more than once.

CREATE TABLE IF NOT EXISTS incident_fixes (
    incident_id   UUID PRIMARY KEY REFERENCES incidents (id) ON DELETE CASCADE,
    decision_id   UUID NOT NULL,
    state         TEXT NOT NULL CHECK (
                      state IN ('proposed', 'running', 'opened', 'rejected',
                                'declined', 'no_test', 'failed')
                  ),
    attempts      INT NOT NULL DEFAULT 0,
    cost_usd      NUMERIC(10, 4) NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL,
    started_at    TIMESTAMPTZ,
    finished_at   TIMESTAMPTZ,
    pr_number     INT,
    error         TEXT                                 -- private
);

CREATE INDEX IF NOT EXISTS incident_fixes_state_idx ON incident_fixes (state);
CREATE INDEX IF NOT EXISTS incident_fixes_started_idx ON incident_fixes (started_at);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON incident_fixes TO minions_app;
    END IF;
END
$$;
