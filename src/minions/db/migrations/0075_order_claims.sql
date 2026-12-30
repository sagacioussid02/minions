-- throughput-value T-2 (#751): the admission claim and its receipts,
-- additive and append-only. One row per attempt: a claim on one frozen order
-- identity, for one purpose (initial_open, or one repair episode), taken
-- under the decision's authorization epoch (order_plan_approvals, 0073).
-- The claim epoch only grows per order and is unique per order, so two
-- visits can never both hold epoch n. Receipts are written once per attempt
-- and kind: one outcome; one reconciliation, only of an uncertain outcome;
-- one reopening, only of a hold (or a spent retry budget). No existing table is altered and nothing
-- writes these rows yet (dark).
-- RLS is strict like 0072/0073: an absent or empty app.tenant_id GUC sees no
-- rows. The app role may SELECT and INSERT only.

CREATE TABLE IF NOT EXISTS order_attempts (
    tenant_id            UUID NOT NULL,
    attempt_id           UUID NOT NULL,
    identity_digest      TEXT NOT NULL CHECK (identity_digest ~ '^[0-9a-f]{64}$'),
    decision_id          UUID NOT NULL,
    authorization_epoch  UUID NOT NULL,
    project_id           UUID NOT NULL,
    generation           INTEGER NOT NULL CHECK (generation >= 1),
    repo                 TEXT NOT NULL CHECK (repo ~ '^[a-z0-9]([a-z0-9-]*[a-z0-9])?/[a-z0-9._-]+$'),
    order_id             TEXT NOT NULL CHECK (order_id <> ''),
    order_revision       TEXT NOT NULL CHECK (order_revision ~ '^[0-9a-f]{64}$'),
    purpose              TEXT NOT NULL CHECK (purpose IN ('initial_open', 'repair')),
    episode_digest       TEXT CHECK (episode_digest ~ '^[0-9a-f]{64}$'),
    claim_epoch          INTEGER NOT NULL CHECK (claim_epoch >= 1),
    previous_epoch       INTEGER GENERATED ALWAYS AS (NULLIF(claim_epoch - 1, 0)) STORED,
    attempt_number       INTEGER NOT NULL CHECK (attempt_number >= 1),
    claimed_at           TIMESTAMPTZ NOT NULL,
    lease_expires_at     TIMESTAMPTZ NOT NULL,
    record               JSONB NOT NULL,
    PRIMARY KEY (tenant_id, attempt_id),
    UNIQUE (tenant_id, identity_digest, claim_epoch),
    -- Contiguous epochs: epoch n > 1 exists only after epoch n - 1 of the
    -- same order.
    CONSTRAINT order_attempts_previous FOREIGN KEY (tenant_id, identity_digest, previous_epoch)
        REFERENCES order_attempts (tenant_id, identity_digest, claim_epoch),
    -- A claim is taken under an approval of the same decision.
    CONSTRAINT order_attempts_authorization FOREIGN KEY (tenant_id, decision_id, authorization_epoch)
        REFERENCES order_plan_approvals (tenant_id, decision_id, epoch),
    CONSTRAINT order_attempts_episode CHECK ((purpose = 'repair') = (episode_digest IS NOT NULL)),
    CONSTRAINT order_attempts_lease CHECK (
        lease_expires_at > claimed_at AND lease_expires_at <= claimed_at + interval '6 hours'
    ),
    CONSTRAINT order_attempts_identity CHECK ((
        jsonb_typeof(record) = 'object'
        AND record->>'attempt_id' = attempt_id::text
        AND record->>'identity_digest' = identity_digest
        AND record->>'authorization_epoch' = authorization_epoch::text
        AND record->>'purpose' = purpose
        AND record->>'claim_epoch' = claim_epoch::text
        AND record->>'attempt_number' = attempt_number::text
        AND (record->>'claimed_at')::timestamptz = claimed_at
        AND (record->>'lease_expires_at')::timestamptz = lease_expires_at
        AND record->'identity'->>'tenant_id' = tenant_id::text
        AND record->'identity'->>'decision_id' = decision_id::text
        AND record->'identity'->>'project_id' = project_id::text
        AND record->'identity'->>'generation' = generation::text
        AND record->'identity'->>'repo' = repo
        AND record->'identity'->>'order_id' = order_id
        AND record->'identity'->>'order_revision' = order_revision
        AND (purpose = 'initial_open') = (jsonb_typeof(record->'episode') = 'null')
    ) IS TRUE)
);

CREATE TABLE IF NOT EXISTS order_attempt_receipts (
    tenant_id   UUID NOT NULL,
    attempt_id  UUID NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('outcome', 'reconciled', 'reopened')),
    state       TEXT NOT NULL,
    reason      TEXT NOT NULL CHECK (reason <> '' AND length(reason) <= 500),
    at          TIMESTAMPTZ NOT NULL,
    evidence    JSONB NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    PRIMARY KEY (tenant_id, attempt_id, kind),
    FOREIGN KEY (tenant_id, attempt_id) REFERENCES order_attempts (tenant_id, attempt_id),
    CONSTRAINT order_attempt_receipts_state CHECK (
        (kind = 'outcome' AND state IN ('pr_opened', 'repaired', 'retryable', 'held_owner',
            'owner_action_required', 'machinery', 'uncertain'))
        OR (kind = 'reconciled' AND state IN ('pr_opened', 'repaired', 'retryable', 'held_owner',
            'owner_action_required', 'machinery'))
        OR (kind = 'reopened' AND state = 'reopened' AND evidence ? 'question_id')
    ),
    CONSTRAINT order_attempt_receipts_pr CHECK (
        state <> 'pr_opened' OR evidence->>'pr_url' ~ '^https://github\.com/[^/]+/[^/]+/pull/[0-9]+$'
    )
);

-- A reconciliation only of an uncertain outcome; a reopening only of a
-- hold; never before the claim; a repair never opens an order and an
-- initial open is never a repair.
CREATE OR REPLACE FUNCTION order_attempt_receipts_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    a_purpose text;
    a_claimed timestamptz;
    prior text;
BEGIN
    SELECT purpose, claimed_at INTO a_purpose, a_claimed
    FROM order_attempts WHERE tenant_id = NEW.tenant_id AND attempt_id = NEW.attempt_id;
    IF NEW.at < a_claimed THEN
        RAISE EXCEPTION 'a receipt cannot predate its claim';
    END IF;
    IF (a_purpose = 'repair' AND NEW.state = 'pr_opened')
        OR (a_purpose = 'initial_open' AND NEW.state = 'repaired') THEN
        RAISE EXCEPTION 'the outcome does not fit the attempt''s purpose';
    END IF;
    IF NEW.kind = 'reconciled' THEN
        SELECT state INTO prior FROM order_attempt_receipts
        WHERE tenant_id = NEW.tenant_id AND attempt_id = NEW.attempt_id AND kind = 'outcome';
        IF prior IS DISTINCT FROM 'uncertain' THEN
            RAISE EXCEPTION 'only an uncertain outcome is reconciled';
        END IF;
    ELSIF NEW.kind = 'reopened' THEN
        SELECT COALESCE(
            (SELECT state FROM order_attempt_receipts WHERE tenant_id = NEW.tenant_id
                AND attempt_id = NEW.attempt_id AND kind = 'reconciled'),
            (SELECT state FROM order_attempt_receipts WHERE tenant_id = NEW.tenant_id
                AND attempt_id = NEW.attempt_id AND kind = 'outcome')) INTO prior;
        -- A spent retry budget is a derived hold, reopened on the order's
        -- last retryable attempt (the store checks it is the last).
        IF prior IS NULL OR prior NOT IN ('held_owner', 'owner_action_required', 'retryable') THEN
            RAISE EXCEPTION 'only a hold is reopened';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS order_attempt_receipts_guard ON order_attempt_receipts;
CREATE TRIGGER order_attempt_receipts_guard BEFORE INSERT ON order_attempt_receipts
    FOR EACH ROW EXECUTE FUNCTION order_attempt_receipts_guard();

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['order_attempts', 'order_attempt_receipts'] LOOP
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
