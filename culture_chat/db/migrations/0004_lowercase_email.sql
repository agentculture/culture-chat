-- Every email in the registry is lowercase. The node compares emails in lowercase, so two
-- rows that differ only in case would name one person twice, and which of them decided that
-- person's state would depend on the order of the rows. This adds the check on people and on
-- grants (whose foreign key compares the exact text).
--
-- A database that already holds such a row is NOT changed: the migration fails with a message
-- that names how many rows break the rule, and nothing of it is applied (the runner's
-- transaction rolls back). Rows are never merged or deleted here, because only the operator
-- can say which of two spellings holds the right state and grants: fix the rows by hand
-- (docs/database.md, "Emails are lowercase"), then start the node again.
DO $$
DECLARE
    bad_people bigint;
    bad_grants bigint;
BEGIN
    SELECT count(*) INTO bad_people FROM people WHERE email <> lower(email);
    SELECT count(*) INTO bad_grants FROM grants WHERE email <> lower(email);
    IF bad_people > 0 OR bad_grants > 0 THEN
        RAISE EXCEPTION 'migration 0004_lowercase_email: % row(s) of people and % row(s) of grants have an email that is not lowercase; fix them by hand (docs/database.md, "Emails are lowercase") and start again', bad_people, bad_grants;
    END IF;
END
$$;

ALTER TABLE people ADD CONSTRAINT people_email_lowercase CHECK (email = lower(email));
ALTER TABLE grants ADD CONSTRAINT grants_email_lowercase CHECK (email = lower(email));
