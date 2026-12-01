"""TLS 1.3 contexts for links: present this node's certificate, trust exactly the trust list's.

A context is made for each connection from the trust list as it is on disk
then, so an entry added or removed takes effect at the next connection
without a restart. No session tickets and no resumption. Chain verification
accepts only a certificate that is itself in the trust list (each is
self-signed and not a CA); after the handshake the caller also requires an
exact match (:meth:`TrustList.node_of`).
"""

from __future__ import annotations

import ssl
from pathlib import Path

from culture_chat.federation.certs import cert_der, cert_pem
from culture_chat.federation.trust import TrustList

HANDSHAKE_TIMEOUT = 5.0


def write_cert(key_path: str | Path, node: str, dest: str | Path) -> Path:
    """Write the node's link certificate (PEM) to ``dest``; returns ``dest``."""
    dest = Path(dest)
    pem = cert_pem(cert_der(key_path, node))
    if not dest.exists() or dest.read_bytes() != pem:
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_bytes(pem)
        tmp.replace(dest)
    return dest


def context(*, server: bool, cert: Path, key: Path, trust: TrustList) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.options |= ssl.OP_NO_TICKET
    ctx.load_cert_chain(str(cert), str(key))
    for der in trust.ders():
        ctx.load_verify_locations(cadata=der)
    return ctx


def peer_der(ssl_object: ssl.SSLObject | ssl.SSLSocket | None) -> bytes | None:
    if ssl_object is None:
        return None
    try:
        return ssl_object.getpeercert(binary_form=True)
    except ValueError:
        return None
