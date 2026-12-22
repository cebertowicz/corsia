"""Which Chrome new managed browser sessions run: the installed one, or a download when it can't be used."""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

from host_access import browser_cli, browser_executables, browser_identity as identity, browser_launch

logger = logging.getLogger(__name__)
FALLBACK = "fallback"  # select_chrome's source for a download standing in for an installed Chrome that failed its check


async def choose(owner: Any, agent_browser: str) -> None:
    """Set the Chrome new sessions launch, and whether it stands in for an installed one that failed its check."""
    chrome, source = await select_chrome(owner, agent_browser)
    user_agent = browser_launch.user_agent(await asyncio.to_thread(browser_launch.chrome_major, chrome))
    owner._chrome, owner._user_agent, owner._chrome_fallback = chrome, user_agent, source == FALLBACK
    logger.info("managed Chrome resolved from %s (%s)", chrome, source)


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
