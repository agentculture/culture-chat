"""The link certificate: self-signed, made from the node key, the same bytes at every start.

Protocol "Transport": each node is authenticated by a self-signed certificate
made from its Ed25519 node key. Every field is fixed (serial from the public
key, validity from 2000 to 9999) and Ed25519 signatures are deterministic, so
one key always gives one certificate. A trust list entry made once therefore
stays valid across restarts, and the certificate carries the public key every
node uses to check that node's event signatures.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.x509.oid import NameOID

_UTC = datetime.timezone.utc
_NOT_BEFORE = datetime.datetime(2000, 1, 1, tzinfo=_UTC)
_NOT_AFTER = datetime.datetime(9999, 12, 31, 23, 59, 59, tzinfo=_UTC)


def _private(key_path: Path) -> Ed25519PrivateKey:
    private = serialization.load_pem_private_key(Path(key_path).read_bytes(), password=None)
    if not isinstance(private, Ed25519PrivateKey):
        raise ValueError(f"{key_path} is not an Ed25519 key")
    return private


def cert_der(key_path: str | Path, node: str) -> bytes:
    """The node's link certificate (DER) for the key at ``key_path``."""
    private = _private(Path(key_path))
    public = private.public_key()
    raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(public)
        .serial_number(int.from_bytes(hashlib.sha256(raw).digest()[:16], "big") >> 1 or 1)
        .not_valid_before(_NOT_BEFORE)
        .not_valid_after(_NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(private, None)
    )
    return cert.public_bytes(serialization.Encoding.DER)


def cert_pem(der: bytes) -> bytes:
    return x509.load_der_x509_certificate(der).public_bytes(serialization.Encoding.PEM)


def public_key_b64(der: bytes) -> str:
    """The raw Ed25519 public key in a certificate, standard base64 (as ``NodeKey`` prints it)."""
    public = x509.load_der_x509_certificate(der).public_key()
    if not isinstance(public, Ed25519PublicKey):
        raise ValueError("the certificate does not hold an Ed25519 key")
    raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def fingerprint(der: bytes) -> str:
    """SHA-256 of the certificate, hex: what an operator compares by eye."""
    return hashlib.sha256(der).hexdigest()


def trust_entry(key_path: str | Path, node: str) -> dict[str, str]:
    """The line another node's trust list needs to admit this node."""
    return {"node": node, "cert": base64.b64encode(cert_der(key_path, node)).decode("ascii")}
