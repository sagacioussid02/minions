-- company-knowledge K-5 step 2 (#750): lesson bindings and lesson events.
-- Two new, append-only tables; no existing table is altered. Dark: nothing in
-- the product writes them yet.
--
--   lesson_bindings: one row per (tenant, lesson). The tenant, canonical
--                    project and generation are copied from the written K-4
--                    retro (knowledge_retros) the lesson was taken from; the
--                    row names that retro and the exact candidate revision.
--                    A retro candidate is the crew's own pattern, so its
--                    protection is 'standard'.
--   lesson_events:   presented and cited only, each bound by a composite
--                    foreign key to exactly its lesson's binding (tenant,
--                    lesson, version, project, generation, seat). Applied and
--                    verified need T-2's authorization epoch and the order's
--                    attempt and terminal receipt; until a later migration
--                    admits them with that evidence, this table refuses them.
--
-- The database enforces what the store promises (Dot, #788 hold 1):
--   * a binding's source must be a WRITTEN retro of the same tenant, canonical
--     project, generation, decision and terminal receipt, holding exactly one
--     candidate of the bound seat and cause (checked against the row, not
--     just its id: a foreign key alone bypasses RLS and ignores scope). The
--     candidate's text and revision are checked by the store, which has the
--     lesson record; the database does not claim to attest them;
--   * a binding is not made before its retro was written;
--   * an event is not used more than 5 minutes before its lesson was bound,
--     nor seen before it happened (the model's own 5-minute skew);
--   * a citation needs a stored presentation of the same lesson version by
--     the same decision and presenting run, no later than the citation.
-- Neither guard touches existing rows of knowledge_retros.
--
-- Strict RLS as 0072/0073: no tenant set means no rows. The app role keeps
-- SELECT and INSERT only. Re-running is a no-op.

CREATE TABLE IF NOT EXISTS lesson_bindings (
    tenant_id           UUID NOT NULL,
    lesson_id           UUID NOT NULL,
    lesson_version      TEXT NOT NULL CHECK (lesson_version ~ '^[0-9a-f]{64}$'),
    project_id          UUID NOT NULL,
    generation          INTEGER NOT NULL CHECK (generation >= 1),
    seat                TEXT NOT NULL CHECK (seat ~ '^[a-z][a-z0-9_]{0,63}$'),
    source_kind         TEXT NOT NULL CHECK (source_kind IN ('retro')),
    source_ref          UUID NOT NULL REFERENCES knowledge_retros (id),
    source_item         TEXT NOT NULL CHECK (source_item <> '' AND length(source_item) <= 512),
    source_revision     TEXT NOT NULL CHECK (source_revision ~ '^[0-9a-f]{64}$'),
    decision_id         TEXT NOT NULL CHECK (decision_id <> '' AND length(decision_id) <= 512),
    terminal_receipt_id TEXT NOT NULL
                        CHECK (terminal_receipt_id <> '' AND length(terminal_receipt_id) <= 512),
    protection          TEXT NOT NULL CHECK (protection IN ('standard', 'owner', 'safety')),
    bound_at            TIMESTAMPTZ NOT NULL,
    binding             JSONB NOT NULL,
    PRIMARY KEY (tenant_id, lesson_id),
    UNIQUE (tenant_id, lesson_id, lesson_version, project_id, generation, seat),
    CONSTRAINT lesson_bindings_retro_standard
        CHECK (source_kind <> 'retro' OR protection = 'standard'),
    CONSTRAINT lesson_bindings_item_seat
        CHECK (split_part(source_item, ':', 1) = seat),
    CONSTRAINT lesson_bindings_identity CHECK ((
        jsonb_typeof(binding) = 'object'
        AND binding->'binding'->>'tenant_id' = tenant_id::text
        AND binding->'binding'->>'lesson_id' = lesson_id::text
        AND binding->'binding'->>'lesson_version' = lesson_version
        AND binding->'binding'->>'project_id' = project_id::text
        AND binding->'binding'->>'generation' = generation::text
        AND binding->'binding'->>'seat' = seat
        AND binding->>'source_kind' = source_kind
        AND binding->>'source_ref' = source_ref::text
        AND binding->>'source_item' = source_item
        AND binding->>'source_revision' = source_revision
        AND binding->>'decision_id' = decision_id
        AND binding->>'terminal_receipt_id' = terminal_receipt_id
        AND binding->>'protection' = protection
        AND (binding->>'bound_at')::timestamptz = bound_at
    ) IS TRUE)
);

CREATE TABLE IF NOT EXISTS lesson_events (
    tenant_id       UUID NOT NULL,
    lesson_id       UUID NOT NULL,
    lesson_version  TEXT NOT NULL,
    project_id      UUID NOT NULL,
    generation      INTEGER NOT NULL,
    seat            TEXT NOT NULL,
    state           TEXT NOT NULL CHECK (state IN ('presented', 'cited')),
    decision_id     TEXT NOT NULL CHECK (decision_id <> '' AND length(decision_id) <= 512),
    run_id          TEXT NOT NULL CHECK (run_id <> '' AND length(run_id) <= 512),
    order_id        TEXT CHECK (order_id IS NULL OR (order_id <> '' AND length(order_id) <= 512)),
    order_revision  TEXT CHECK (order_revision IS NULL OR order_revision ~ '^[0-9a-f]{64}$'),
    evidence        TEXT CHECK (evidence IS NULL OR (evidence <> '' AND length(evidence) <= 512)),
    source_time     TIMESTAMPTZ NOT NULL,
    observed_at     TIMESTAMPTZ NOT NULL,
    idempotency_key TEXT NOT NULL CHECK (idempotency_key ~ '^[0-9a-f]{64}$'),
    event           JSONB NOT NULL,
    PRIMARY KEY (tenant_id, idempotency_key),
    CONSTRAINT lesson_events_binding FOREIGN KEY
        (tenant_id, lesson_id, lesson_version, project_id, generation, seat)
        REFERENCES lesson_bindings (tenant_id, lesson_id, lesson_version, project_id,
                                    generation, seat),
    CONSTRAINT lesson_events_typed CHECK (
        evidence IS NULL
        AND ((state = 'presented' AND order_id IS NULL AND order_revision IS NULL)
             OR (state = 'cited' AND order_id IS NOT NULL AND order_revision IS NOT NULL))
    ),
    -- The model's own rule: an event is not seen before it happens (5 min skew).
    CONSTRAINT lesson_events_observed CHECK (source_time <= observed_at + interval '5 minutes'),
    CONSTRAINT lesson_events_identity CHECK ((
        jsonb_typeof(event) = 'object'
        AND event->'scope'->>'tenant_id' = tenant_id::text
        AND event->'scope'->>'lesson_id' = lesson_id::text
        AND event->'scope'->>'lesson_version' = lesson_version
        AND event->'scope'->>'project_id' = project_id::text
        AND event->'scope'->>'generation' = generation::text
        AND event->'scope'->>'seat' = seat
        AND event->>'state' = state
        AND event->>'decision_id' = decision_id
        AND event->>'run_id' = run_id
        AND event->>'order_id' IS NOT DISTINCT FROM order_id
        AND event->>'order_revision' IS NOT DISTINCT FROM order_revision
        AND event->>'evidence' IS NOT DISTINCT FROM evidence
        AND (event->>'source_time')::timestamptz = source_time
        AND (event->>'observed_at')::timestamptz = observed_at
    ) IS TRUE)
);
CREATE INDEX IF NOT EXISTS lesson_events_lesson
    ON lesson_events (tenant_id, lesson_id, source_time);

CREATE OR REPLACE FUNCTION lesson_bindings_source_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM knowledge_retros r
        WHERE r.id = NEW.source_ref
          AND r.tenant_id = NEW.tenant_id
          AND r.project_id = NEW.project_id
          AND r.generation = NEW.generation
          AND r.decision_id = NEW.decision_id
          AND r.terminal_receipt_id = NEW.terminal_receipt_id
          AND r.status = 'written'
          AND r.written_at IS NOT NULL
          AND NEW.bound_at >= r.written_at
          AND jsonb_typeof(r.lessons) = 'array'
          AND (SELECT count(*) FROM jsonb_array_elements(r.lessons) c
               WHERE c->>'seat' = NEW.seat
                 AND (c->>'seat') || ':' || (c->>'cause') = NEW.source_item) = 1
    ) THEN
        RAISE EXCEPTION 'lesson binding without its written source retro and candidate'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE OR REPLACE TRIGGER lesson_bindings_source_guard
    BEFORE INSERT ON lesson_bindings
    FOR EACH ROW EXECUTE FUNCTION lesson_bindings_source_guard();

CREATE OR REPLACE FUNCTION lesson_events_citation_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM lesson_bindings b
        WHERE b.tenant_id = NEW.tenant_id
          AND b.lesson_id = NEW.lesson_id
          AND NEW.source_time >= b.bound_at - interval '5 minutes'
    ) THEN
        RAISE EXCEPTION 'a lesson event that predates the lesson''s binding'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.state = 'cited' AND NOT EXISTS (
        SELECT 1 FROM lesson_events p
        WHERE p.tenant_id = NEW.tenant_id
          AND p.lesson_id = NEW.lesson_id
          AND p.lesson_version = NEW.lesson_version
          AND p.state = 'presented'
          AND p.decision_id = NEW.decision_id
          AND p.run_id = NEW.run_id
          AND p.source_time <= NEW.source_time
    ) THEN
        RAISE EXCEPTION 'a citation without that run''s presentation of the lesson'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE OR REPLACE TRIGGER lesson_events_citation_guard
    BEFORE INSERT ON lesson_events
    FOR EACH ROW EXECUTE FUNCTION lesson_events_citation_guard();

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['lesson_bindings', 'lesson_events'] LOOP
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
