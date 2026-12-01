"""The contract validator, now in the package (``culture_chat.protocol.schema_subset``).

The server validates frames and events with it, so it moved out of ``tests/``.
This module keeps the old import path, which the protocol documents name, working.
"""

from culture_chat.protocol.schema_subset import (  # noqa: F401
    ASSERTIONS,
    STRUCTURAL,
    SUPPORTED,
    Error,
    Registry,
    UnresolvableRef,
    Validator,
    walk,
)
