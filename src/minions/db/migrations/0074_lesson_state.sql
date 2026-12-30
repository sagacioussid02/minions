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
--   lesson_events:   presented / cited / applied / verified, each bound by a
--                    composite foreign key to exactly its lesson's binding
--                    (tenant, lesson, version, project, generation, seat).
--                    The store records only presented and cited for now.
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
    state           TEXT NOT NULL CHECK (state IN ('presented', 'cited', 'applied', 'verified')),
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
        CASE state
            WHEN 'presented' THEN order_id IS NULL AND order_revision IS NULL
                                  AND evidence IS NULL
            WHEN 'cited' THEN order_id IS NOT NULL AND order_revision IS NOT NULL
                              AND evidence IS NULL
            ELSE order_id IS NOT NULL AND order_revision IS NOT NULL AND evidence IS NOT NULL
        END
    ),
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
