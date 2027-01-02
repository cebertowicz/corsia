"""What a managed agent-browser session launches with: the saved sign-in profile and headless stealth.

The profile directory holds the cookie database, so it is a secret: it lives under CORSIA private state,
and ``tools.host_path_policy`` closes that root to every agent route, leases included.
"""
from __future__ import annotations

import logging
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

PROFILE_ROOT_NAME = "browser-profile"
# Copies of the saved sign-in for sessions that cannot share the profile; they live inside the profile root.
COPIES_DIR_NAME = "copies"
PAGE_REPORTS_FILE = "declarative_performance_observer.db"  # Chrome's own name for it, in the profile's Default folder
STEALTH_INIT_SCRIPT = Path(__file__).with_name("browser_stealth_init.js")
# No spaces: agent-browser splits --args on whitespace.
HEADLESS_SCREEN = "--screen-info={1920x1080}"
_OWNER_KEY = re.compile(r"[A-Za-z0-9_-]{1,128}")
_CHROME_VERSION = re.compile(r"(\d+)\.\d+\.\d+\.\d+")
_PLATFORM_TOKENS = {
    "Darwin": "Macintosh; Intel Mac OS X 10_15_7",
    "Windows": "Windows NT 10.0; Win64; x64",
}


def profile_root() -> Path:
    """The folder of saved sign-in profiles, under the instance's state root."""
    from infra.config import STATE_ROOT
    return STATE_ROOT / PROFILE_ROOT_NAME


def profile_dir(thread_id: str) -> Path | None:
    """Resolve the instance's saved profile only for a thread with a valid owner."""
    # Contributor workspaces run in separate instances with separate state roots.
    # Unknown owners fail closed to an ephemeral session.
    owner = _owner_key(thread_id)
    return profile_root() / owner if owner is not None else None


def forget_open_pages(profile: str) -> None:
    """Delete the profile's record of the pages its last browser had open: when it closes, and before the next starts.

    Chrome launches with --restore-last-session to keep session cookies (browser_chrome.chrome_argv), and
    that flag also reopens the last browser's pages, which may be another thread's (#3834). Chrome reads
    those pages from Default/Sessions; the cookies stay in the cookie database.
    """
    sessions = Path(profile) / "Default" / "Sessions"
    if sessions.is_symlink() or sessions.is_file():
        sessions.unlink()
    elif sessions.exists():
        shutil.rmtree(sessions)


def delete_page_reports(profile: str | Path) -> None:
    """Delete the file where Chrome keeps pages' performance reports in this profile; raise if it can't be deleted.

    Only for a Chrome that CORSIA started: that store is off in it (browser_chrome.CHROME_FLAGS), so it doesn't have
    the file open. Only these names are touched, and a link at one of them is removed, not followed.
    """
    folder = Path(profile) / "Default"
    if folder.is_symlink():
        raise RuntimeError("the browser profile's folder is a link")
    for suffix in ("", "-journal", "-wal", "-shm"):
        (folder / f"{PAGE_REPORTS_FILE}{suffix}").unlink(missing_ok=True)


def copy_path(session: str) -> Path:
    """Where a concurrent session's copy of the saved sign-in is kept; removed when it closes."""
    return profile_root() / COPIES_DIR_NAME / f"{session}.json"


def _owner_key(thread_id: str) -> str | None:
    from infra.database import get_db
    try:
        db = get_db()
        try:
            row = db.execute("SELECT user_id FROM threads WHERE id = ?", (thread_id,)).fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        logging.getLogger(__name__).warning("browser sign-in owner lookup failed", exc_info=True)
        return None
    owner = row[0] if row is not None else None
    return owner if isinstance(owner, str) and _OWNER_KEY.fullmatch(owner) else None


def chrome_major(chrome: str | None) -> str | None:
    """The major version of the Chrome that will launch, or None when it cannot be told."""
    if chrome:
        try:
            out = subprocess.run([chrome, "--version"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        if match := _CHROME_VERSION.search(out):
            return match[1]
        return None
    # agent-browser's own download is a folder named chrome-<version>.
    for folder in sorted((Path.home() / ".agent-browser" / "browsers").glob("chrome-*"), reverse=True):
        if match := _CHROME_VERSION.search(folder.name):
            return match[1]
    return None


def user_agent(major: str | None) -> str | None:
    """Chrome's own user agent for this version, without the ``HeadlessChrome`` token."""
    if major is None:
        return None
    token = _PLATFORM_TOKENS.get(platform.system(), "X11; Linux x86_64")
    return f"Mozilla/5.0 ({token}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"


def inherited_args() -> list[str]:
    """Preserve launch settings without overriding owned listeners, profiles or origins."""
    from host_access.browser_identity import BrowserIdentityError
    # Match Chrome argv's splitlines() boundaries before checking each switch.
    inherited = [part.strip() for line in os.environ.get("AGENT_BROWSER_ARGS", "").splitlines()
                 for part in line.split(",") if part.strip()]
    if sys.platform == "linux":
        inherited = [cleaned for arg in inherited if (cleaned := re.sub(
            r"(?<!\S)--(?:no-sandbox|disable-setuid-sandbox)(?:=[^\s]*)?(?=\s|$)", "", arg
        ).strip())]
    for arg in inherited:
        switch = re.split(r"[=\s]", arg.lstrip("-"), maxsplit=1)[0].lower()
        if switch in {"explicitly-allowed-ports", "host-resolver-rules", "remote-allow-origins", "remote-debugging-port",
                      "remote-debugging-address", "user-data-dir"}:
            raise BrowserIdentityError(f"managed browser refuses --{switch}; remove it from AGENT_BROWSER_ARGS")
    return inherited


def has_switch(args: list[str], name: str) -> bool:
    """Whether ``args`` already set the switch ``name``, with or without a value."""
    return any(re.split(r"[=\s]", arg.lstrip("-"), maxsplit=1)[0].lower() == name for arg in args)


def managed_launch_args(ua: str | None, *, headless: bool) -> str:
    """Inherited switches plus the ones every managed launch adds, separated by newlines for direct Chrome launch.

    Fake media devices keep a page's camera or microphone request from ever reaching the real
    device, so no site can make the operating system ask the person for that permission.
    agent-browser also splits ``--args`` on whitespace; pass a spaced user agent separately.
    """
    inherited = inherited_args()
    ours = ["--disable-blink-features=AutomationControlled", "--use-fake-device-for-media-stream"]
    if headless and ua:
        ours.append(f"--user-agent={ua}")
    if headless:
        # Headless Chrome reports an 800x600 screen, which no desktop display has (#3897).
        if not has_switch(inherited, "screen-info"):
            ours.append(HEADLESS_SCREEN)
    return "\n".join([*inherited, *(arg for arg in ours if arg not in inherited)])
