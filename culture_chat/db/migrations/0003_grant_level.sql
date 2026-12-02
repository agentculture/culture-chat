-- The level of a grant (owner's decision of 2026-12-02): ``read`` sees a room and sends
-- nothing into it, ``write`` is everything a grant allowed before. Every grant that exists
-- when this runs keeps what it allowed, so it becomes ``write``. The node reads the level
-- with the rest of the registry (culture_chat/db/registry.py).
ALTER TABLE grants
    ADD COLUMN level text NOT NULL DEFAULT 'write' CHECK (level IN ('read', 'write'));
