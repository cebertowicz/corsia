"""The urgent-push signing key (R13): one P-256 key pair in the key store, read only by `resolve_vapid()`.

The entry is ``push-vapid-key`` under the reserved prefix ``push-``: never labelled, so Settings › Keys does not list it, and
no route sets, clears or reads it. Its value is the private key's 32 bytes in base64url; the public half is derived, never
stored. First generation happens on the first Enable through ``ensure_key()``: it reads and creates inside one write
transaction, so two browsers enabling at the same moment get the same key.
"""

from __future__ import annotations

import sqlite3

from cryptography.hazmat.primitives.asymmetric import ec

from infra import key_store
from infra.database import write_transaction
from infra.push_crypto import b64u, private_from_bytes, unb64u, vapid_public

#: The reason a send logs when the key is gone (a restore without the key file, or a first Enable that never completed).
KEY_MISSING_REASON = "push key missing"


def _decode(value: str | None) -> ec.EllipticCurvePrivateKey | None:
    if not value:
        return None
    try:
        raw = unb64u(value)
        return private_from_bytes(raw) if len(raw) == 32 else None
    except ValueError:
        return None


def resolve_vapid(*, db: sqlite3.Connection | None = None) -> ec.EllipticCurvePrivateKey | None:
    """The signing key, or None when none is stored or the stored value is not a key. The one reader of the entry."""
    return _decode(key_store.resolve_names([key_store.PUSH_VAPID_KEY], db=db).get(key_store.PUSH_VAPID_KEY))


def ensure_key(*, db: sqlite3.Connection | None = None) -> str:
    """The application server key (the public half, base64url), creating the pair if none exists.

    Read and create in one write transaction: a concurrent caller waits for the write lock and then finds the key.
    A stored value that is not a key counts as missing and is replaced.
    """
    with write_transaction(db, scope="push_key_ensure") as conn:
        private = resolve_vapid(db=conn)
        if private is None:
            private = ec.generate_private_key(ec.SECP256R1())
            raw = private.private_numbers().private_value.to_bytes(32, "big")
            key_store.set_managed_value(key_store.PUSH_VAPID_KEY, b64u(raw), db=conn)
    return vapid_public(private)
