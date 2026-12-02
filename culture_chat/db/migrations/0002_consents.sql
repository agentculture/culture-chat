-- Consents of people (design record Decision 4: the registry holds people, grants and
-- consents). One row per consent a person gave: the versions of the terms and the privacy
-- notice they accepted, whether they allowed training, and when. The address the person
-- connected from is not kept. Written by the import of an irc-lens copy
-- (culture_chat/db/people_import.py); nothing in the node reads it yet.
CREATE TABLE consents (
    id bigserial PRIMARY KEY,
    email text NOT NULL REFERENCES people (email) ON DELETE CASCADE,
    tos_version text NOT NULL,
    privacy_version text NOT NULL,
    train boolean NOT NULL DEFAULT false,
    consented_at timestamptz NOT NULL,
    UNIQUE (email, consented_at, tos_version, privacy_version)
);
