"""This install's own key for a relay connection. Only its public half ever leaves the machine."""
from __future__ import annotations

import base64
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from infra.devices_identity import _secure_file, _write_private_file
from infra.key_store_values import keys_dir


class KeyUnusable(Exception):
    """The key can't be used, and making another one wouldn't help: the relay only knows this one."""


def _path() -> Path:
    """Beside the key store's file: every sandbox profile already closes that folder, leases included."""
    return keys_dir() / "relay-connection.pem"


def create() -> str:
    """Make the key for a new connection and return its public half; one left by an unfinished setup is reused."""
    path = _path()
    if path.exists():
        return public_half(load())
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    key = Ed25519PrivateKey.generate()
    _write_private_file(path, key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    return public_half(key)


def load() -> Ed25519PrivateKey:
    """Read the key after checking who owns the file and who may read it. Never makes one."""
    path = _path()
    try:
        _secure_file(path)
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except FileNotFoundError:
        raise KeyUnusable("the connection's key file is missing; remove the connection and set it up again") from None
    except RuntimeError:
        raise KeyUnusable("the connection's key file can be read by others or belongs to another account") from None
    except ValueError:
        raise KeyUnusable("the connection's key file is damaged; remove the connection and set it up again") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise KeyUnusable("the connection's key file holds another kind of key; remove the connection and set it up again")
    return key


def remove() -> None:
    _path().unlink(missing_ok=True)


def public_half(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes_raw()).decode()
