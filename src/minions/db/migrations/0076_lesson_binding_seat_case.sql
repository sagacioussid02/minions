-- #818: a retro lesson with a capitalized role name never saved in
-- production. Bindings carry the canonical seat (lessons.state._seat:
-- stripped, lowercased, '-' and ' ' as '_'), but the source guard of
-- migration 0074 matched the retro's stored candidate seat exactly, so a
-- candidate recorded as e.g. "Engineer" failed the guard and the insert
-- was refused. The guard now normalizes the candidate's seat the same way
-- before comparing, both for the seat itself and for the seat part of
-- source_item. Nothing else changes; re-running is a no-op
-- (CREATE OR REPLACE).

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
               WHERE lower(replace(replace(btrim(c->>'seat'), '-', '_'), ' ', '_')) = NEW.seat
                 AND lower(replace(replace(btrim(c->>'seat'), '-', '_'), ' ', '_'))
                     || ':' || (c->>'cause') = NEW.source_item) = 1
    ) THEN
        RAISE EXCEPTION 'lesson binding without its written source retro and candidate'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
