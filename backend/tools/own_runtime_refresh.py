"""Keep the Node and uv CORSIA downloaded at the pinned version after an update.

The Linux installer links its copies into ``~/.local/bin``, which comes first on the service's
PATH, so a link left on an older copy would hide the new pin. At start the links move to the
pinned copy, and the copies it replaced go at a later start, once nothing can still be using them.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from tools import managed_runtime
from tools.managed_runtime import ManagedRuntimeError

log = logging.getLogger(__name__)
# What scripts/install.sh links for each runtime.
_LINKED_COMMANDS = {"node": ("node", "npm", "npx"), "uv": ("uv", "uvx")}


def _own_links(kind: str) -> list[Path]:
    """The installer's links to this runtime; a tool or link of the person's own is never one."""
    copies = managed_runtime.runtime_cache_root() / kind
    links = [Path.home() / ".local" / "bin" / command for command in _LINKED_COMMANDS[kind]]
    return [link for link in links if link.is_symlink() and Path(os.readlink(link)).is_relative_to(copies)]


def _point(link: Path, target: Path) -> None:
    """Move a link in one step, so a command run meanwhile finds the old copy or the new one."""
    staged = link.with_name(f".{link.name}.corsia-new")
    staged.unlink(missing_ok=True)
    staged.symlink_to(target)
    os.replace(staged, link)


def refresh_own_runtimes() -> None:
    """Move the installer's links to the pinned Node and uv, or delete the copies they replaced.

    A failure is logged and leaves the links on the copy they had; the next start tries again.
    """
    for kind in _LINKED_COMMANDS:
        try:
            pinned = managed_runtime.pinned_executable_path(kind)
            if pinned is None:
                continue
            behind = [link for link in _own_links(kind) if Path(os.readlink(link)).parent != pinned.parent]
            if behind:
                managed_runtime.ensure_runtime(kind, arch=managed_runtime.machine_key())
                for link in behind:
                    _point(link, pinned.with_name(link.name))
            elif managed_runtime.installed_runtime_path(kind) is not None:
                # The pinned copy was here before this start, so nothing started since uses another.
                managed_runtime.remove_other_versions(kind)
        except (ManagedRuntimeError, OSError) as exc:
            log.warning("could not move CORSIA's %s to its pinned version: %s", kind, exc)
