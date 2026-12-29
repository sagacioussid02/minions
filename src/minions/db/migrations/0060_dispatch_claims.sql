-- Dispatch claims (clean-sprint-unblock PR-C, design D-C3 / A8).
--
-- The transactional unique ACTIVE claim for new dispatch: one active
-- claim per work identity (task id, repo issue, or recorded scope),
-- tenant/project-scoped, with a fencing token + holder checked at
-- side effects and at commit. Capacity is reserved atomically with
-- the claim across DISTINCT identities too (the Postgres store takes
-- a per-plan advisory lock inside the acquire transaction) — this is
-- explicitly NOT modelled on MergeSlotStore (#588 last-slot race).
-- A released claim's row is deleted; TTL applies only to untouched
-- claims (a touched claim is reconciled before reacquire, never
-- freed by expiry alone).
--
-- Additive and idempotent: one new table only.

CREATE TABLE IF NOT EXISTS dispatch_claims (
    tenant_id        TEXT NOT NULL,
    project          TEXT NOT NULL,
    plan_decision_id TEXT NOT NULL,
    task_id          TEXT NOT NULL,
    issue_key        TEXT,
    scope_key        TEXT,
    holder           TEXT NOT NULL,
    fencing          BIGINT NOT NULL,
    touched          BOOLEAN NOT NULL DEFAULT FALSE,
    acquired_at      TIMESTAMPTZ NOT NULL,
    expires_at       TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, project, task_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS dispatch_claims_issue_idx
    ON dispatch_claims (tenant_id, project, issue_key) WHERE issue_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS dispatch_claims_scope_idx
    ON dispatch_claims (tenant_id, project, scope_key) WHERE scope_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS dispatch_claims_plan_idx
    ON dispatch_claims (tenant_id, project, plan_decision_id);
