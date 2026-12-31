-- Canonical sprint lifecycle (One Source of Truth PR 5 task 2; gate
-- artifact pr5-sprint-transition-table.md, decisions D1–D5 approved
-- Dec 20, 2026).
--
-- One row in `sprints` is the only sprint lifecycle authority: no more
-- deriving "the current sprint" from MAX(sprint_number) over decisions,
-- from the tenant-less `sprint_counters` table, or from job success.
-- `sprint_counters` is NOT dropped here — its drop is a separate
-- deployment gate (reader/writer census + soak + archived snapshot +
-- sign-off; see the PR 5 stage receipts).
--
-- Additive and idempotent: new tables only.

CREATE TABLE IF NOT EXISTS sprints (
    sprint_id            UUID PRIMARY KEY,
    tenant_id            TEXT,
    project_key          TEXT NOT NULL,
    display_number       INT  NOT NULL,
    window_start         TIMESTAMPTZ,
    window_end           TIMESTAMPTZ,
    cadence              TEXT,
    timezone             TEXT,
    state                TEXT NOT NULL,
    blocked              JSONB,
    current_revision_id  UUID,
    approved_revision_id UUID,
    decision_id          TEXT,
    closed_at            TIMESTAMPTZ,
    close_reason         TEXT,
    report_id            TEXT,
    kpi_verdict          TEXT,
    idempotency_key      TEXT NOT NULL,
    payload              JSONB NOT NULL DEFAULT '{}'::jsonb,
    writer_fleet         TEXT,
    writer_commit        TEXT,
    writer_db            TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, project_key, display_number),
    UNIQUE (idempotency_key)
);

-- At most one pending sprint per (tenant, project) — gate §1/§5.
CREATE UNIQUE INDEX IF NOT EXISTS sprints_one_pending
    ON sprints (tenant_id, project_key) WHERE state = 'pending';

CREATE INDEX IF NOT EXISTS sprints_project_state
    ON sprints (tenant_id, project_key, state);

-- Plan revisions: approval binds to the exact revision (gate §6 / #550).
-- A material edit supersedes the current revision; the old one is kept.
CREATE TABLE IF NOT EXISTS sprint_revisions (
    revision_id   UUID PRIMARY KEY,
    sprint_id     UUID NOT NULL REFERENCES sprints (sprint_id),
    revision_no   INT  NOT NULL,
    plan          JSONB NOT NULL DEFAULT '{}'::jsonb,
    risk          TEXT,
    superseded_at TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (sprint_id, revision_no)
);

-- Append-only transition receipts: every lifecycle change lands here
-- (gate §3). Historical replay (state as of T) derives from these rows;
-- current rows are never mutated to answer history.
CREATE TABLE IF NOT EXISTS sprint_transitions (
    transition_id UUID PRIMARY KEY,
    -- Nullable: a T13 missed-window receipt names no sprint (none was
    -- created for the missed window, and no number was burned).
    sprint_id     UUID REFERENCES sprints (sprint_id),
    transition    TEXT NOT NULL,
    from_state    TEXT,
    to_state      TEXT NOT NULL,
    reason        TEXT,
    payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
    writer_fleet  TEXT,
    writer_commit TEXT,
    writer_db     TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS sprint_transitions_by_sprint
    ON sprint_transitions (sprint_id, created_at);

-- Per-project number sequence: display numbers are allocated inside the
-- creation transaction from this row (gate §5), never from
-- sprint_counters. Burn-on-draft: an allocated number is never reused.
CREATE TABLE IF NOT EXISTS sprint_sequences (
    tenant_id    TEXT,
    project_key  TEXT NOT NULL,
    next_number  INT  NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, project_key)
);
