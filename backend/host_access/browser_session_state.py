"""Private state types and errors for one owned native browser session."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
import time
from typing import Iterator, Literal, Sequence

from host_access import browser_cli, browser_identity as identity
from host_access.browser_chrome import ChromeProcess

BrowserTerminalState = Literal["running", "resetting", "closed", "death_unverified"]
# How long one browser command may run before its owner gives up on it, when its caller names no limit.
COMMAND_TIMEOUT = 30.0


@dataclass(frozen=True, slots=True)
class BrowserSessionRecord:
    """One backend-lifetime ownership binding, never reconstructed from a PID alone."""

    thread_id: str = field(repr=False)
    session: str = field(repr=False)
    lease_id: str | None = field(default=None, repr=False)
    show_window: bool = field(default=False, repr=False)
    shared: bool = field(default=False, repr=False)
    admitted_at: float = field(default_factory=time.time, repr=False)
    binding: identity.DaemonBinding | None = field(default=None, repr=False)
    terminal_state: BrowserTerminalState = "running"
    # The saved sign-in profile this session launches with, or None when it runs on a throwaway profile.
    profile: str | None = field(default=None, repr=False)
    # The thread whose open session holds that profile; this session starts from a copy of its sign-in.
    copy_of: str | None = field(default=None, repr=False)
    # This throwaway browser stands in for the saved profile's, whose Chrome failed its signature check.
    stand_in: bool = field(default=False, repr=False)
    # The saved profile whose sign-in this session holds, in it or in a copy; a site clear there fences it.
    site_profile: str | None = field(default=None, repr=False)
    profile_notice: str | None = field(default=None, repr=False)

    @property
    def pid(self) -> int | None:
        """Read the daemon PID from its canonical immutable binding."""
        return self.binding.pid if self.binding is not None else None

    @property
    def saved_sign_in(self) -> bool:
        """Whether agents work under a saved sign-in's limits: on the profile, a copy of it, or its stand-in."""
        return bool(self.profile or self.copy_of or self.stand_in)


@dataclass(slots=True)
class BrowserRuntime:
    """Mutable command and cleanup state belonging to one session record."""

    record: BrowserSessionRecord
    command_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Serializes a guard and its command without holding the lifecycle lock during cleanup.
    action_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    chrome: ChromeProcess | None = None
    profile_notice_sent: bool = False
    attempt_started_at: float | None = None
    attempt: browser_cli.CommandResult | None = None
    close_task: asyncio.Task[None] | None = None
    # Set when a failed close's leftovers were not all confirmed gone; the site-clear fence then stays up.
    leftover: bool = False

    @property
    def close_acknowledged(self) -> bool:
        """Whether the daemon answered this session's close; it may still be exiting."""
        close = self.close_task
        return close is not None and close.done() and not close.cancelled() and close.exception() is None


class BrowserSessionError(RuntimeError):
    """A browser session could not be admitted or safely used."""

    # Whether the command may have acted before this error. False only where the error is known to come before that.
    may_have_run = True


@contextmanager
def nothing_sent() -> Iterator[None]:
    """For the part of a command that comes before it acts: an error raised in it says the command can't have run."""
    try:
        yield
    except BrowserSessionError as exc:
        exc.may_have_run = False
        raise


class PageCrashed(BrowserSessionError):
    """The page, or a frame of it, crashed. A question under way then has no answer, so what it asked for may have been done."""


class CdpCallError(BrowserSessionError):
    """Chrome refused one command. ``reason`` is its own text, for the caller to compare; it can quote the
    request's params, so never log or show it."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class BrowserSetupError(BrowserSessionError):
    """Installation, version or mode refusal before any session effect."""

    may_have_run = False

    @property
    def tool_message(self) -> str:
        """Name the real cause and its fix; nothing was started, so nothing needs cleanup."""
        return (f"Error: browser tools are not set up: {self}. No browser session was started, so nothing "
                "needs cleanup. Tell the user this setup step; browser tools work once it is fixed.")


def error_name(exc: BaseException) -> str:
    """For logs: the type of ``exc`` and of the error it wraps, never their text (it can name runtime identity)."""
    cause = exc.__cause__
    return f"{type(exc).__name__} from {type(cause).__name__}" if cause is not None else type(exc).__name__


class BrowserSessionCleanupError(BrowserSessionError):
    """Unresolved ownership with an explicit next action, never closure evidence."""

    # "pending": a close is still draining. "restart": the thread's next browser action stops what is left of it
    # and starts a fresh browser; nobody has to act.
    def __init__(self, message: str, *, recovery: Literal["pending", "restart"] = "restart") -> None:
        super().__init__(message)
        self.recovery = recovery

    @property
    def tool_message(self) -> str:
        """Give the agent a safe action without exposing runtime identity."""
        if self.recovery == "pending":
            return "Error: browser cleanup is still pending. Allow the retained client or acknowledged daemon cleanup to finish before a later browser_close; do not repeatedly retry."
        return ("Error: the browser stopped responding. CORSIA stops what is left of it at the next browser command. "
                "Run the browser command again; a fresh browser starts once nothing is left holding its profile, "
                "and you may need to sign in again.")


def raise_cleanup_failures(failures: Sequence[BaseException | None]) -> None:
    unresolved = [failure for failure in failures if failure is not None]
    if unresolved:
        pending = all(isinstance(failure, BrowserSessionCleanupError) and failure.recovery == "pending" for failure in unresolved)
        raise BrowserSessionCleanupError("browser owner retained unresolved cleanup", recovery="pending" if pending else "restart") from unresolved[0]
