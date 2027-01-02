"""The Chrome process group owned by one managed browser session."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import socket
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.request import urlopen

import psutil

from host_access import browser_launch, browser_own_address, browser_ports

if TYPE_CHECKING:
    from host_access.browser_frame_watch import FrameWatch
    from host_access.browser_ua_hints import PageKeeper

logger = logging.getLogger(__name__)

LISTENER_UNVERIFIED = "managed browser listener ownership could not be verified"
ENDPOINT_MISMATCH = "managed browser endpoint did not match its reserved listener"
CHROME_EXITED = "managed Chrome exited during startup"
CHROME_NOT_STARTED = "managed Chrome did not start its reserved listener"

# agent-browser 0.31.2 native Chrome defaults, captured from a normal launch.
# Keep the normal flags here: managed sessions attach rather than launching again.
# DeclarativePerformanceObserver is ours: Chrome opens that store at its lowest priority, and the first delete of a
# site's data after a start waited for it. A site clear deletes the store's file (browser_launch.delete_page_reports).
CHROME_FLAGS = (
    "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
    "--disable-backgrounding-occluded-windows", "--disable-component-update", "--disable-default-apps",
    "--disable-hang-monitor", "--disable-popup-blocking", "--disable-prompt-on-repost", "--disable-sync",
    "--disable-features=Translate,DeclarativePerformanceObserver",
    "--enable-features=NetworkService,NetworkServiceInProcess",
    "--metrics-recording-only", "--password-store=basic", "--use-mock-keychain",
)


def chrome_argv(executable: str, port: int, profile: Path, *, headless: bool, ua: str | None) -> list[str]:
    """The single launch argument source for saved and temporary profiles."""
    # Chrome deletes session cookies at startup unless it is restoring the last session, so without it
    # a sign-in that set only session cookies is gone after any close of the saved profile.
    flags = [*CHROME_FLAGS, "--restore-last-session", f"--remote-debugging-port={port}",
             "--remote-debugging-address=127.0.0.1", f"--host-resolver-rules={browser_own_address.resolver_rules()}",
             f"--user-data-dir={profile}", *browser_launch.managed_launch_args(ua, headless=headless).splitlines()]
    if headless:
        flags.append("--headless=new")
        # Headless Chrome sizes its window from the screen; keep the size it had on its 800x600 one (#3897).
        if not browser_launch.has_switch(flags, "window-size"):
            flags.append("--window-size=756,556")
    return [executable, *_one_disabled_list(flags)]


def _one_disabled_list(flags: list[str]) -> list[str]:
    """Join every ``--disable-features`` into one, so that an inherited one can't replace ours.

    ``browser_launch.inherited_args`` splits at commas, so an inherited list's later names follow it as bare words.
    """
    names: list[str] = []
    others: list[str] = []
    in_list = False
    for flag in flags:
        switch, _, value = flag.partition("=")
        if switch in {"--disable-features", "-disable-features"}:
            names.append(value)
            in_list = True
        elif in_list and not flag.startswith("-"):
            names.append(flag)
        else:
            others.append(flag)
            in_list = False
    return [f"--disable-features={','.join(name for name in names if name)}", *others]


def require_listener(pid: int, port: int) -> None:
    """Verify the listener on the owned child, never by inspecting unrelated processes."""
    connections = psutil.Process(pid).net_connections(kind="tcp")
    if not any(item.status == psutil.CONN_LISTEN and item.laddr.port == port
               and item.laddr.ip in {"127.0.0.1", "::1"} for item in connections):
        raise RuntimeError(LISTENER_UNVERIFIED)


def browser_endpoint(port: int) -> str:
    with urlopen(f"http://127.0.0.1:{port}/json/version", timeout=0.3) as response:
        endpoint = json.load(response).get("webSocketDebuggerUrl")
    if not isinstance(endpoint, str) or not endpoint.startswith(f"ws://127.0.0.1:{port}/"):
        raise RuntimeError(ENDPOINT_MISMATCH)
    return endpoint


async def _ended_while_starting(child: asyncio.subprocess.Process) -> RuntimeError:
    """Log how a Chrome that has already ended did so; a negative status is the signal that ended it.

    Its own output is discarded, so this is all that is left to tell a crash from a refusal to start.
    """
    logger.warning("managed Chrome ended while starting (exit status %s)", await child.wait())
    return RuntimeError(CHROME_EXITED)


@dataclass
class ChromeProcess:
    """Own the child handle, group, reserved stream socket and temporary profile."""

    process: asyncio.subprocess.Process
    cdp_port: int
    stream_port: int
    stream_reservation: socket.socket | None
    temporary_profile: Path | None
    endpoint: str = ""
    closed: bool = False
    keeper: PageKeeper | None = None  # Connected to every page; headless, it fills their version details (#3897) and keeps the passkey dialog off.
    frames: FrameWatch | None = None  # Records the frames of sites recorded on the session's saved profile.
    saved_profile: str | None = None  # The saved profile it runs on; None for a throwaway one.

    @classmethod
    async def launch(cls, executable: str, *, profile: str | None, headless: bool, ua: str | None,
                     record: tuple[Path, str], site_profile: str | None = None) -> ChromeProcess:
        """Start Chrome and write its record to ``record`` (socket directory, session) before any wait.

        ``site_profile`` is the profile its sites are recorded on; a throwaway browser has one and no ``profile``.
        """
        cdp, stream = browser_ports.reserve_pair()
        temporary = None
        child = None
        owned = None
        copy_lock = None
        try:
            browser_launch.inherited_args()  # Reject unsafe switches before creating private state.
            if profile is None:
                from host_access.browser_copy_sweep import share_folder
                root = browser_launch.profile_root()
                copy_lock = await share_folder(root)
                temporary = Path(tempfile.mkdtemp(prefix="session-", dir=root))
            target = Path(profile) if profile else temporary
            assert target is not None
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
            cdp_port, stream_port = cdp.getsockname()[1], stream.getsockname()[1]
            argv = await asyncio.to_thread(chrome_argv, executable, cdp_port, target, headless=headless, ua=ua)
            cdp.close()
            # Shield the spawn so cancellation cannot lose a newly created child handle.
            spawning = asyncio.create_task(asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True))
            try:
                child = await asyncio.shield(spawning)
            except asyncio.CancelledError:
                child = await spawning
                raise
            owned = cls(child, cdp_port, stream_port, stream, temporary, saved_profile=profile)
            # Record the child before the first wait: a backend that dies from here on leaves a Chrome
            # the dead-owner sweep can find. Only the milliseconds since the spawn are unrecorded.
            from host_access.browser_identity import BrowserPidAbsent
            from host_access.browser_owner_lock import record_launched_chrome
            recording = asyncio.create_task(asyncio.to_thread(
                record_launched_chrome, record[0], record[1], owned, profile))
            try:
                try:
                    await asyncio.shield(recording)
                except asyncio.CancelledError:
                    await recording
                    raise
            except BrowserPidAbsent as exc:  # it exited before it could be recorded
                raise await _ended_while_starting(child) from exc
            if copy_lock is not None:
                os.close(copy_lock)
                copy_lock = None
            for _ in range(100):
                if child.returncode is not None:
                    raise await _ended_while_starting(child)
                try:
                    await asyncio.to_thread(require_listener, child.pid, cdp_port)
                    owned.endpoint = await asyncio.to_thread(browser_endpoint, cdp_port)
                    await owned._watch(ua if headless else None, site_profile, hidden=headless)
                    return owned
                except (OSError, ValueError, RuntimeError, psutil.Error):
                    await asyncio.sleep(0.1)
            raise RuntimeError(CHROME_NOT_STARTED)
        except BaseException:
            cdp.close()
            stream.close()
            if owned is not None:
                await asyncio.shield(owned.close())
            elif child is not None:
                await asyncio.shield(cls(child, 0, 0, None, temporary, saved_profile=profile).close())
            elif temporary is not None:
                shutil.rmtree(temporary)
            raise
        finally:
            if copy_lock is not None:
                os.close(copy_lock)

    async def _watch(self, ua: str | None, site_profile: str | None, *, hidden: bool) -> None:
        """Connect to every page before any agent does, so the first one is covered too."""
        if site_profile and self.frames is None:
            from host_access.browser_frame_watch import FrameWatch
            self.frames = FrameWatch(site_profile)
            await self.frames.start()
        if hidden or self.frames is not None:
            from host_access.browser_ua_hints import PageKeeper
            self.keeper = await PageKeeper.start(self.endpoint, ua, self.frames, hidden=hidden)

    @property
    def exited(self) -> bool:
        """Chrome ended without our close: it crashed, was killed, or the person quit its window."""
        return not self.closed and self.process.returncode is not None

    def release_stream(self) -> None:
        if self.stream_reservation is not None:
            self.stream_reservation.close()
            self.stream_reservation = None

    async def close(self) -> None:
        """Flush the saved profile, then terminate every remaining group member."""
        if self.closed:
            return
        self.release_stream()
        if self.keeper is not None:
            await self.keeper.stop()
            self.keeper = None
        if self.frames is not None:
            await self.frames.stop()
            self.frames = None
        if self.endpoint and self.process.returncode is None:
            from host_access.browser_cdp import CdpClient
            with contextlib.suppress(Exception):
                async with CdpClient(self.endpoint) as cdp:
                    await asyncio.wait_for(cdp.call("Browser.close"), 2)
            # Browser.close acknowledges before Chrome finishes flushing the profile.
            # Give that exit time to complete before signalling the remaining group.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.process.wait(), 5)
        self._signal_group(signal.SIGTERM)
        try:
            await asyncio.wait_for(self.process.wait(), 5)
        except asyncio.TimeoutError:
            self._signal_group(signal.SIGKILL, unbounded_next=True)
            await self.process.wait()
        # The leader may have exited before a helper. The private group remains ours.
        self._signal_group(signal.SIGKILL)
        for _ in range(50):
            if not self._group_present():
                if self.temporary_profile is not None:
                    shutil.rmtree(self.temporary_profile)
                    self.temporary_profile = None
                self._forget_open_pages()
                self.closed = True
                return
            await asyncio.sleep(0.1)
        raise RuntimeError("managed Chrome process group has not exited")

    def _forget_open_pages(self) -> None:
        """Delete the saved profile's record of the pages this browser had open, once its whole group has gone.

        Run here, not in a thread, so that it is normally over before another browser starts on the profile. If one has
        started (a launch cancelled twice allows it), all it loses is this record, which every launch deletes before
        Chrome starts. That is also why a failure here doesn't fail the close.
        """
        if self.saved_profile is None:
            return
        try:
            browser_launch.forget_open_pages(self.saved_profile)
        except OSError as exc:
            logger.warning("the closed browser's record of its open pages was not deleted (%s)", type(exc).__name__)

    def _signal_group(self, selected: signal.Signals, *, unbounded_next: bool = False) -> None:
        """Signal the group; a macOS denial is settled by close()'s next bounded step.

        macOS denies a signal to a group whose only members have exited and are not yet
        reaped. After TERM, the leader's 5-second exit wait reaps it (asyncio is its sole
        reaper) or times out into KILL; after the last KILL, the absence check proves the
        group gone or raises. The timeout's KILL is followed by an unbounded wait, so a
        denial there stands and is raised while the leader still runs.
        """
        try:
            os.killpg(self.process.pid, selected)
        except ProcessLookupError:
            pass
        except PermissionError:
            if unbounded_next and self.process.returncode is None:
                raise

    def _group_present(self) -> bool:
        try:
            os.killpg(self.process.pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # exited members not yet reaped still hold the group
        return True
