-- company-knowledge K-4 follow-up: make the retro tables' grants match their
-- rules. 0028's default privileges give minions_app SELECT, INSERT, UPDATE
-- and DELETE on every new table in public, so 0069's own GRANTs only added to
-- that. Nothing deletes a retro, and an addendum is append-only, so take back
-- what the app role must not do, on these two tables only:
--   knowledge_retros:        keeps SELECT, INSERT, UPDATE (a pending retro is
--                            updated to written or unverified); loses DELETE
--                            and TRUNCATE.
--   knowledge_retro_addenda: keeps SELECT, INSERT; loses UPDATE, DELETE and
--                            TRUNCATE.
-- 0069 itself is not changed. Re-running is a no-op.

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') THEN
        REVOKE DELETE, TRUNCATE ON knowledge_retros FROM minions_app;
        GRANT SELECT, INSERT, UPDATE ON knowledge_retros TO minions_app;
        REVOKE UPDATE, DELETE, TRUNCATE ON knowledge_retro_addenda FROM minions_app;
        GRANT SELECT, INSERT ON knowledge_retro_addenda TO minions_app;
    END IF;
END
$$;
