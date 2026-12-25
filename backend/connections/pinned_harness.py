"""Install CORSIA's own checked copy of Claude Code and Codex.

Agents never run the person's copy (``connections.PINNED_HARNESSES``). The copy is
fetched only for a vendor this install uses, so a local-only setup downloads nothing.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path

from connections import PINNED_HARNESSES
from infra.background_tasks import track_background_task

log = logging.getLogger(__name__)

# One background install per vendor; startup and every re-check share it.
_installs: dict[str, asyncio.Task[None]] = {}


def install_pinned(vendor: str, *, should_stop: Callable[[], bool] | None = None) -> Path:
    """Install this machine's pinned copy if missing and return its executable.

    Older versions stay: a live chat keeps the path it started with and resumes on it, so
    only the next start removes them (``install_used_harnesses``).

    Raises ``ManagedRuntimeError`` (``ManagedRuntimeCancelled`` once ``should_stop`` says
    so); the caller turns it into its own failure state.
    """
    from tools.managed_runtime import ensure_runtime, machine_key

    return ensure_runtime(vendor, arch=machine_key(), should_stop=should_stop)


def vendor_in_use(vendor: str, *, db=None) -> bool:
    """The person has this vendor's own CLI, or a signed-in CORSIA account for it.

    A signed-out account, or the ``legacy`` Default every migrated install got for each
    seeded connection, is not use: counting it would download both CLIs for a local-only person.
    """
    from cli_location import service_binary
    from connections.vendor_accounts import list_accounts

    if service_binary(vendor):
        return True
    return any(account["state"] == "signed_in" for account in list_accounts(provider=vendor, db=db))


async def install_if_used(vendor: str) -> bool:
    """Install the pinned copy when it is missing and this install uses the vendor.

    True when a copy was installed now. A failed download raises ``ManagedRuntimeError``.
    """
    from infra.db_async import run_in_db
    from tools.managed_runtime import installed_runtime_path

    if installed_runtime_path(vendor) is not None or not await run_in_db(vendor_in_use, vendor):
        return False
    await asyncio.to_thread(install_pinned, vendor)
    return True


async def _install_then_check(vendor: str) -> None:
    """Install a missing copy for a vendor in use, then record it, read its catalogs and tell model screens.

    A failure is logged and changes nothing: the previous copy, if there is one, keeps
    running, else the row stays ``not_installed``. Nothing retries here. The next start,
    the Install button, or the next re-check tries again.
    """
    from connections.source_state import check_harness_source
    from infra.state.ws import schedule_models_changed

    try:
        if not await install_if_used(vendor):
            return
        await check_harness_source(vendor)
        schedule_models_changed()
    except Exception as exc:  # the row keeps saying what can run
        log.warning("could not set up CORSIA's %s copy: %s", vendor, exc)


def start_install(vendor: str) -> asyncio.Task[None]:
    """Start the background install of a missing copy, or join the one already running.

    A re-check calls this and returns the current state at once; it never waits on the download.
    """
    task = _installs.get(vendor)
    if task is None or task.done():
        task = _installs[vendor] = asyncio.create_task(
            _install_then_check(vendor), name=f"pinned_harness:install_then_check:{vendor}")
        track_background_task(task)
        task.add_done_callback(_resume_held_inputs)
    return task


def install_running(vendor: str) -> bool:
    """Whether a background install of this vendor's copy has started and not ended yet."""
    task = _installs.get(vendor)
    return task is not None and not task.done()


def _resume_held_inputs(task: asyncio.Task[None]) -> None:
    """Offer inputs held for an install to the driver once it ends: they run, or fail visibly if it failed."""
    if task.cancelled():  # shutdown: they stay held for the next start
        return
    from infra.unavailable_model_recovery import schedule_unavailable_model_recovery

    schedule_unavailable_model_recovery()


async def install_used_harnesses() -> None:
    """After startup, off its path: install the pinned copy for each vendor in use.

    A copy installed now is recorded on its row and its accounts' catalogs are read,
    since startup discovery ran without it. A copy that was already here is the only
    one chats have used since this start, so its older versions go.
    Missing copies start together, so ``install_running`` holds for each from the outset.
    """
    from tools.managed_runtime import installed_runtime_path, remove_other_versions

    missing = {vendor: start_install(vendor) for vendor in PINNED_HARNESSES if installed_runtime_path(vendor) is None}
    await asyncio.gather(*missing.values())
    for vendor in PINNED_HARNESSES:
        if vendor in missing:
            continue
        try:
            await asyncio.to_thread(remove_other_versions, vendor)
        except Exception as exc:
            log.warning("could not remove older versions of CORSIA's %s copy: %s", vendor, exc)
