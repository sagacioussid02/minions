-- Sprint window corrections (openspec/changes/sprint-window-correction).
--
-- Before #725 and #726 a console approval left the decision payload without
-- resolved_at, so the close pass froze some sprint windows from the plan's
-- creation time. Those sprints' audit, floor, lead and terminal records are
-- immutable and stay as written. A correction re-judges the sprint on the
-- window that starts at its approval time and is stored HERE, beside the
-- originals, one row per sprint per rules version.
--
-- Additive and idempotent: one new table, no existing row changes.

CREATE TABLE IF NOT EXISTS sprint_window_corrections (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL,
    project         TEXT NOT NULL,
    decision_id     TEXT NOT NULL,
    sprint_number   INTEGER,
    rules_version   TEXT NOT NULL,
    reason          TEXT NOT NULL,
    original_start  TIMESTAMPTZ NOT NULL,
    original_end    TIMESTAMPTZ NOT NULL,
    corrected_start TIMESTAMPTZ NOT NULL,
    corrected_end   TIMESTAMPTZ NOT NULL,
    original        JSONB NOT NULL DEFAULT '{}'::jsonb,
    corrected       JSONB NOT NULL DEFAULT '{}'::jsonb,
    applied_by      TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT sprint_window_corrections_one_per_rules
        UNIQUE (tenant_id, project, decision_id, rules_version)
);

CREATE INDEX IF NOT EXISTS sprint_window_corrections_decision
    ON sprint_window_corrections (tenant_id, decision_id);
