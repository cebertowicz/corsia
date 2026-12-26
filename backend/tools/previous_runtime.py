"""Keep a pinned CLI running on its older verified copy until the updated pin is fetched."""
from __future__ import annotations

import json
from pathlib import Path

from tools import managed_runtime
from tools.managed_runtime import ManagedRuntimeError, RuntimePin


def _version_key(version: str) -> tuple[int, ...] | None:
    """A dotted-number version in comparable form; None for anything else."""
    parts = version.split(".")
    return tuple(int(part) for part in parts) if all(part.isascii() and part.isdigit() for part in parts) else None


def _recorded_pin(directory: Path) -> RuntimePin | None:
    """The pin an installed copy was checked against when it was fetched, from its marker."""
    try:
        record = json.loads(managed_runtime._marker_path(directory).read_text(encoding="utf-8"))
        fields = {key: value for key, value in record.items() if key not in ("kind", "arch")}
        pin = RuntimePin(**fields)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if not all(isinstance(value, str) for value in fields.values()) or not managed_runtime._safe_member(pin.executable):
        return None
    return pin if pin.sha512 or pin.sha256 else None


def usable_runtime_path(kind: str, *, root: Path | None = None) -> Path | None:
    """The executable to run now: the current pin's, else the newest older copy CORSIA verified.

    An update that moves a pin leaves the older copy in use until the new one is fetched, so
    a slow or failed download takes nothing away. ``installed_runtime_path`` still says whether
    the current pin is here, which is what decides a download. Fetches nothing.
    """
    if current := managed_runtime.installed_runtime_path(kind, root=root):
        return current
    try:
        selected, pin = managed_runtime._pin(kind, managed_runtime.machine_key())
    except ManagedRuntimeError:
        return None
    pinned = _version_key(pin.version)
    parent = (root or managed_runtime.runtime_cache_root()) / kind
    if pinned is None or not parent.is_dir():
        return None
    older = [(key, entry / selected) for entry in parent.iterdir()
             if not entry.is_symlink() and (key := _version_key(entry.name)) is not None and key < pinned]
    for _key, install in sorted(older, reverse=True):
        previous = _recorded_pin(install)
        if (previous and previous.version == install.parent.name
                and managed_runtime._valid_install(install, kind, selected, previous)):
            return managed_runtime._expected_executable(install, previous)
    return None
