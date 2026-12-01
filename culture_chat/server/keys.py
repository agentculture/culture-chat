"""The node's Ed25519 key: made once, kept owner-only, signs every event this node originates.

One of the modules that import ``cryptography`` (the server's one runtime
dependency, approved by the owner); the others are under ``federation/``, for
link certificates. The client never imports it.
"""

from __future__ import annotations

import base64
import os
import stat
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from culture_chat.store import signing_input

SIG_PREFIX = "ed25519:"


class KeyFileError(OSError):
    """The key file cannot be used: unreadable, malformed, or open to others."""


class NodeKey:
    """One node's private key. ``public_b64`` is the raw public key in standard base64."""

    def __init__(self, private: Ed25519PrivateKey):
        self._private = private
        raw = private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.public_b64 = base64.b64encode(raw).decode("ascii")

    @classmethod
    def load_or_create(cls, path: str | Path) -> NodeKey:
        """Read the key at ``path``, or make one there (mode 0600, directory 0700)."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return cls._load(path)
        private = Ed25519PrivateKey.generate()
        pem = private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        with os.fdopen(fd, "wb") as handle:
            handle.write(pem)
            handle.flush()
            os.fsync(handle.fileno())
        return cls(private)

    @classmethod
    def _load(cls, path: Path) -> NodeKey:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise KeyFileError(f"{path} is open to other users (mode {mode:o}); chmod 600 it")
        try:
            private = serialization.load_pem_private_key(path.read_bytes(), password=None)
        except (ValueError, TypeError) as err:
            raise KeyFileError(f"{path} is not an unencrypted PEM key: {err}") from None
        if not isinstance(private, Ed25519PrivateKey):
            raise KeyFileError(f"{path} is not an Ed25519 key")
        return cls(private)

    def sign(self, event: dict[str, Any]) -> str:
        """The ``sig`` value for ``event`` (its own ``sig``, if any, is left out of the input)."""
        signature = self._private.sign(signing_input(event))
        return SIG_PREFIX + base64.b64encode(signature).decode("ascii")

    @staticmethod
    def verify(public_b64: str, event: dict[str, Any]) -> bool:
        """Whether ``event['sig']`` is the signature of the key ``public_b64`` over the event."""
        sig = event.get("sig")
        if not isinstance(sig, str) or not sig.startswith(SIG_PREFIX):
            return False
        try:
            public = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64, validate=True))
            raw = base64.b64decode(sig[len(SIG_PREFIX) :], validate=True)
            public.verify(raw, signing_input(event))
        except (InvalidSignature, ValueError):
            return False
        return True
