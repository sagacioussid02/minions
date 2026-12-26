-- Dedicated sprint close pass (clean-sprint-unblock PR-D, design D-D).
--
-- Durable, transactional storage for the close pass:
--   sprint_close_claims       — the ONE scoped claim per (tenant, project,
--                               decision, frozen window); fencing token +
--                               holder checked at side effects and commit.
--                               NOT modelled on MergeSlotStore (#588).
--   sprint_close_receipts     — phase-keyed stage receipts, append-only;
--                               the latest receipt per key decides whether
--                               the stage is satisfied (a `failed` latest
--                               receipt does NOT satisfy the key).
--   sprint_close_terminal     — the immutable terminal floor receipt (and
--                               the terminal UNVERIFIED / legacy-backfill
--                               close records), one per sprint, first write
--                               wins.
--   sprint_close_fulfillments — append-only late-merge fulfillment /
--                               correction records; identity is
--                               (decision, PR, head at merge).
--
-- Additive and idempotent: new tables only.

CREATE TABLE IF NOT EXISTS sprint_close_claims (
    tenant_id    TEXT NOT NULL,
    project      TEXT NOT NULL,
    decision_id  TEXT NOT NULL,
    window_start TIMESTAMPTZ NOT NULL,
    holder       TEXT NOT NULL,
    fencing      BIGINT NOT NULL,
    touched      BOOLEAN NOT NULL DEFAULT FALSE,
    acquired_at  TIMESTAMPTZ NOT NULL,
    expires_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, project, decision_id, window_start)
);

CREATE TABLE IF NOT EXISTS sprint_close_receipts (
    seq          BIGSERIAL PRIMARY KEY,
    tenant_id    TEXT NOT NULL,
    project      TEXT NOT NULL,
    decision_id  TEXT NOT NULL,
    window_start TIMESTAMPTZ NOT NULL,
    window_end   TIMESTAMPTZ NOT NULL,
    phase        TEXT NOT NULL,
    stage        TEXT NOT NULL,
    outcome      TEXT NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    written_ids  JSONB NOT NULL DEFAULT '[]'::jsonb,
    failure      JSONB,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, project, decision_id, window_start, phase, stage, seq)
);
CREATE INDEX IF NOT EXISTS sprint_close_receipts_key_idx
    ON sprint_close_receipts (tenant_id, project, decision_id, window_start, phase, stage, seq);

CREATE TABLE IF NOT EXISTS sprint_close_terminal (
    tenant_id    TEXT NOT NULL,
    project      TEXT NOT NULL,
    decision_id  TEXT NOT NULL,
    receipt_id   TEXT NOT NULL,
    kind         TEXT NOT NULL,
    payload      JSONB NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, project, decision_id)
);

CREATE TABLE IF NOT EXISTS sprint_close_fulfillments (
    tenant_id    TEXT NOT NULL,
    project      TEXT NOT NULL,
    decision_id  TEXT NOT NULL,
    pr_number    INT NOT NULL,
    head_at_merge TEXT NOT NULL DEFAULT '',
    payload      JSONB NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, project, decision_id, pr_number, head_at_merge)
);
