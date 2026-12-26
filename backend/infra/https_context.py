"""The verifying TLS context for connections CORSIA's own Python makes to the internet.

Python trusts the certificate list the operating system keeps in ``/etc/ssl``. This context trusts
the same list, a certificate someone added there or through ``SSL_CERT_FILE`` included, less the
roots Mozilla has withdrawn. Pass it to every ``urlopen`` that leaves this machine, and hand
``certificate_list`` to a program CORSIA starts that would read the system's list itself.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import ssl
from pathlib import Path

# SHA-256 of each withdrawn root's certificate.
WITHDRAWN_ROOTS = frozenset({
    "86a1ecba089c4a8d3bbe2734c612ba341d813e043cf9e8a862cd5c57a36bbe6b",  # emSign ECC Root CA - G3
})
_PEM = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.DOTALL)
_HASHED_NAME = re.compile(r"[0-9a-f]{8}\.\d+")  # the only names OpenSSL looks up in a certificate folder


def _default_certificates() -> list[bytes]:
    """Every certificate Python trusts by default, from its file and its folder, as DER.

    Read from the files because ``SSLContext.get_ca_certs`` leaves out a self-signed server
    certificate and anything in the folder.
    """
    paths = ssl.get_default_verify_paths()
    files = [Path(paths.cafile)] if paths.cafile else []
    if paths.capath:
        # glob, unlike iterdir, finds nothing in a folder it may not list
        files += sorted(entry for entry in Path(paths.capath).glob("*") if _HASHED_NAME.fullmatch(entry.name))
    found: dict[bytes, None] = {}
    for file in files:
        try:
            text = file.read_text(encoding="latin-1")
        except OSError:  # one unreadable file doesn't cost the rest
            continue
        for block in _PEM.findall(text):
            with contextlib.suppress(ValueError):  # nor does one damaged entry
                found[ssl.PEM_cert_to_DER_cert(block)] = None
    return list(found)


def _kept_certificates() -> list[bytes] | None:
    """The default certificates less the withdrawn roots; None when there is nothing to leave out."""
    certificates = _default_certificates()
    kept = [der for der in certificates if hashlib.sha256(der).hexdigest() not in WITHDRAWN_ROOTS]
    return None if len(kept) == len(certificates) else kept


def certificate_list() -> str | None:
    """The kept certificates as PEM text; None when the system's own list needs no change."""
    kept = _kept_certificates()
    return None if kept is None else "".join(map(ssl.DER_cert_to_PEM_cert, kept))


def client_context() -> ssl.SSLContext:
    """A fresh client context: certificate required, host name checked, withdrawn roots refused."""
    default = ssl.create_default_context()
    kept = _kept_certificates()
    if kept is None:
        return default
    # A loaded root can't be taken out of a context, so build one from the rest.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.options = default.options
    context.verify_flags = default.verify_flags
    for der in kept:
        with contextlib.suppress(ssl.SSLError):  # not a certificate after all
            context.load_verify_locations(cadata=der)
    return context
