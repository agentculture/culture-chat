-- The database roles of the web and embed programs (culture-agents spec 2026-12-02, the
-- security lens on design record Decisions 4 and 10): only the node reads people and grants.
--
-- * <database>_web: the web program. It reads vectors (for a drawing, and only for messages
--   the person's own node session returned) and keeps its own browser sessions. It cannot read
--   or change people, grants or consents.
-- * <database>_embed: the embed program. It writes vectors and reads which message ids
--   already have one, so it does not embed a message twice. Nothing else.
--
-- Roles belong to the whole Postgres server, so each carries the name of this database: the
-- programs of one chat database are never given rights in another on the same server. Both
-- read the migration ledger (so each refuses a schema it does not know) and program_roles
-- (which names them). They are group roles (NOLOGIN): the operator makes one login role per
-- program and grants it the group (docs/database.md, "The programs' roles").
--
-- A role of that name that already exists is used only when it holds no right beyond a plain
-- group role's: not a superuser, no BYPASSRLS, CREATEROLE, CREATEDB or REPLICATION, no LOGIN,
-- and a member of no other role. Otherwise the migration stops, says what is wrong and changes
-- nothing (the role included). Where the chat's role may not create roles, it stops with a
-- message saying what to run once as the superuser, and nothing of it is applied.
--
-- CONNECT on this database is taken from PUBLIC and given to the role that migrates (the
-- chat's role) and the two program roles; the database's owner keeps its own. CREATE on the
-- schema public is taken from PUBLIC (Postgres 14 and older grant it). Postgres 14 or newer.
-- First what must hold before anything is made: the server's version, and a database name short
-- enough that its two role names fit in 63 bytes (longer ones would be cut, to the same name).
DO $$
DECLARE
    db text := current_database();
BEGIN
    IF current_setting('server_version_num')::int < 140000 THEN
        RAISE EXCEPTION 'migration 0005_program_roles: Postgres 14 or newer is needed (docs/database.md)';
    END IF;
    IF octet_length(db) > 57 THEN
        RAISE EXCEPTION 'migration 0005_program_roles: the database name % is longer than 57 bytes, so its roles %_web and %_embed would not fit in 63; use a shorter database name (docs/database.md, "The programs'' roles")', db, db, db;
    END IF;
END
$$;

-- The table comes next so that the block below reads the two names from it.
-- Which role is which program's: the programs check, at each start, that they connect as a
-- login role of theirs and nothing more (culture_chat/db/connect.py, check_program_role).
CREATE TABLE program_roles (
    program text PRIMARY KEY CHECK (program IN ('web', 'embed')),
    role_name name NOT NULL UNIQUE
);
INSERT INTO program_roles (program, role_name)
VALUES ('web', current_database() || '_web'), ('embed', current_database() || '_embed');

DO $$
DECLARE
    wanted text;
    existing record;
    wrong text;
BEGIN
    FOR wanted IN SELECT role_name::text FROM program_roles ORDER BY program DESC LOOP
        SELECT r.oid, r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb, r.rolcanlogin,
               r.rolreplication
          INTO existing FROM pg_catalog.pg_roles r WHERE r.rolname = wanted;
        IF NOT FOUND THEN
            BEGIN
                EXECUTE format('CREATE ROLE %I NOLOGIN', wanted);
            EXCEPTION
                WHEN duplicate_object OR unique_violation THEN
                    NULL;  -- another program starting at the same moment made it
                WHEN insufficient_privilege THEN
                    RAISE EXCEPTION 'migration 0005_program_roles: the role % does not exist and the chat''s role may not create it; run CREATE ROLE % NOLOGIN once as the superuser (docs/database.md, "The programs'' roles") and start again', wanted, quote_ident(wanted);
            END;
            CONTINUE;
        END IF;
        SELECT concat_ws(', ',
                   CASE WHEN existing.rolsuper THEN 'SUPERUSER' END,
                   CASE WHEN existing.rolbypassrls THEN 'BYPASSRLS' END,
                   CASE WHEN existing.rolcreaterole THEN 'CREATEROLE' END,
                   CASE WHEN existing.rolcreatedb THEN 'CREATEDB' END,
                   CASE WHEN existing.rolreplication THEN 'REPLICATION' END,
                   CASE WHEN existing.rolcanlogin THEN 'LOGIN' END,
                   (SELECT 'a member of ' || string_agg(g.rolname, ', ' ORDER BY g.rolname)
                      FROM pg_catalog.pg_auth_members m
                      JOIN pg_catalog.pg_roles g ON g.oid = m.roleid
                     WHERE m.member = existing.oid))
          INTO wrong;
        IF wrong <> '' THEN
            RAISE EXCEPTION 'migration 0005_program_roles: the role % already exists with more rights than a program role may hold (%); it was not changed and nothing was applied. Take those rights away (or drop the role) as the superuser and start again (docs/database.md, "The programs'' roles")', wanted, wrong;
        END IF;
    END LOOP;
END
$$;

REVOKE ALL ON people, grants, consents, web_sessions, vectors, schema_version, program_roles
    FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

DO $$
DECLARE
    db text := current_database();
    web text := db || '_web';
    embed text := db || '_embed';
BEGIN
    -- A role that existed may hold rights on these tables from before: none is kept.
    EXECUTE format('REVOKE ALL ON people, grants, consents, web_sessions, vectors, '
                   'schema_version, program_roles FROM %I, %I', web, embed);
    EXECUTE format('GRANT SELECT ON schema_version, program_roles TO %I, %I', web, embed);
    EXECUTE format('GRANT SELECT ON vectors TO %I', web);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON web_sessions TO %I', web);
    EXECUTE format('GRANT SELECT (message_id), INSERT ON vectors TO %I', embed);
    EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', db);
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I, %I, %I', db, current_user, web, embed);
    IF has_database_privilege('public', db, 'CONNECT') THEN
        RAISE EXCEPTION 'migration 0005_program_roles: CONNECT on the database % could not be taken from PUBLIC; migrate as the database''s owner (docs/database.md, "The programs'' roles")', db;
    END IF;
END
$$;
