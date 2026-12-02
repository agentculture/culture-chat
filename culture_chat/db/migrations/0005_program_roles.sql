-- The database roles of the web and embed programs (culture-agents spec 2026-12-02, the
-- security lens on design record Decisions 4 and 10): only the node reads people and grants.
--
-- * culture_chat_web: the web program. It reads vectors (for a drawing, and only for messages
--   the person's own node session returned) and keeps its own browser sessions. It cannot read
--   or change people, grants or consents.
-- * culture_chat_embed: the embed program. It writes vectors and reads which message ids
--   already have one, so it does not embed a message twice. Nothing else.
--
-- Both read the migration ledger, so each refuses a schema it does not know. They are group
-- roles (NOLOGIN): the operator makes one login role per program and grants it the group
-- (docs/database.md, "The programs' roles"). Roles belong to the whole server, not to this
-- database: a role that already exists is used as it is. Where the role running this may not
-- create roles, the migration stops with a message saying what to run once as the superuser,
-- and nothing of it is applied.
DO $$
DECLARE
    wanted text;
BEGIN
    FOREACH wanted IN ARRAY ARRAY['culture_chat_web', 'culture_chat_embed'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = wanted) THEN
            BEGIN
                EXECUTE format('CREATE ROLE %I NOLOGIN', wanted);
            EXCEPTION
                WHEN duplicate_object OR unique_violation THEN
                    NULL;  -- another program starting at the same moment made it
                WHEN insufficient_privilege THEN
                    RAISE EXCEPTION 'migration 0005_program_roles: the role % does not exist and the chat''s role may not create it; run CREATE ROLE % NOLOGIN once as the superuser (docs/database.md, "The programs'' roles") and start again', wanted, wanted;
            END;
        END IF;
    END LOOP;
END
$$;

REVOKE ALL ON people, grants, consents, web_sessions, vectors, schema_version FROM PUBLIC;

GRANT SELECT ON schema_version TO culture_chat_web, culture_chat_embed;

GRANT SELECT ON vectors TO culture_chat_web;
GRANT SELECT, INSERT, UPDATE, DELETE ON web_sessions TO culture_chat_web;

GRANT SELECT (message_id), INSERT ON vectors TO culture_chat_embed;
