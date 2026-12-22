"""Which Chrome new managed browser sessions run: the installed one, or a download when it can't be used."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
import sys
from typing import Any, Iterator

from host_access import browser_cli, browser_executables, browser_identity as identity, browser_launch

logger = logging.getLogger(__name__)
FALLBACK = "fallback"  # select_chrome's source for a download standing in for an installed Chrome that failed its check


@contextlib.contextmanager
def setup_errors() -> Iterator[None]:
    """A browser that can't be set up is refused before admission; it never enters cleanup state."""
    from host_access.browser_session_state import BrowserSetupError
    try:
        yield
    except identity.BrowserIdentityError as exc:
        raise BrowserSetupError(str(exc)) from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise BrowserSetupError("Shared browser setup could not complete; try browser setup again") from exc


async def for_new_session(owner: Any) -> bool:
    """Choose the Chrome a session is about to open; report whether it stands in for an installed one.

    A Chrome that passed its check stays chosen. A stand-in does not: the next session to open checks the installed
    Chrome again, so a failed check signs out only the sessions that were opening while it ran. Those share one
    check, and no lock is held for it, so browsers already open keep answering.
    """
    check = owner._chrome_check
    if check is None or check.done() and (check.cancelled() or check.exception() or check.result()):
        check = owner._chrome_check = asyncio.create_task(_choose(owner, owner._native.path))
    with setup_errors():
        return await asyncio.shield(check)  # One session giving up must not end the check for the others.


async def _choose(owner: Any, agent_browser: str) -> bool:
    chrome, source = await select_chrome(owner, agent_browser)
    user_agent = browser_launch.user_agent(await asyncio.to_thread(browser_launch.chrome_major, chrome))
    owner._chrome, owner._user_agent = chrome, user_agent
    logger.info("managed Chrome resolved from %s (%s)", chrome, source)
    return source == FALLBACK


async def select_chrome(owner: Any, agent_browser: str) -> tuple[str | None, str]:
    """The Chrome agent-browser launches; with none installed, fetch agent-browser's own first."""
    chrome, source = await asyncio.to_thread(browser_cli.chrome_executable)
    if sys.platform == "darwin":
        from host_access import browser_download
        # With no Chrome installed, the saved profile only ever meets a download, so replacing one keeps sign-ins.
        replacement = "private-download" if chrome is None else FALLBACK
        if chrome is None:
            chrome = await asyncio.to_thread(browser_cli.downloaded_chrome_executable)
        if chrome is not None:
            try:
                return await asyncio.to_thread(browser_executables.trusted_chrome, chrome), source
            except identity.BrowserIdentityError as exc:
                logger.warning("%s Chrome failed its signature check (%s); using the private download",
                               "downloaded" if replacement != FALLBACK else "installed",
                               type(exc.__cause__ or exc).__name__)
        return await browser_download.install(agent_browser, owner.socket_dir), replacement
    if source == "default" and await asyncio.to_thread(browser_cli.chrome_download_missing):
        # No Chrome on this Mac: agent-browser's own install fetches Chrome for Testing
        # into the person's home, with no admin step.
        install = await owner._invoke((agent_browser, "install"), timeout=browser_cli.CHROME_INSTALL_TIMEOUT)
        if install.completion != "exited" or install.timed_out or install.returncode:
            logger.warning("agent-browser install failed: completion=%s timed_out=%s exit=%s stderr=%s",
                           install.completion, install.timed_out, install.returncode, (install.stderr or "")[-500:])
            raise identity.BrowserIdentityError(
                "agent-browser could not download its browser (Chrome for Testing); "
                "try again, and tell the person if it keeps failing")
    return chrome, source
