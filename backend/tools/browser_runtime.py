"""Execution, cleanup and capability adapters for the browser tool family."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from host_access import browser_cli, browser_control, browser_output_blanking
from host_access.browser_identity import BrowserIdentityError
from host_access.browser_sessions import (
    BrowserSessionCleanupError,
    BrowserSessionError,
    BrowserSetupError,
)
from host_access.processes import PROCESS_OWNER
from tools.base import Tool

log = logging.getLogger(__name__)

_AGENT_BROWSER_BIN = "agent-browser"
_DEFAULT_TIMEOUT = 30
COMMAND_FAILED = "browser command failed. Stop automatic retries and inform the user if browser work remains blocked."


def _native_problem() -> str | None:
    """Apply the owner's own executable admission, so capability and use agree."""
    try:
        browser_cli.resolve_native(_AGENT_BROWSER_BIN)
    except BrowserIdentityError as exc:
        return str(exc)
    return None


def _check_installed() -> str | None:
    """Return None if agent-browser is admissible, or a setup error string."""
    problem = _native_problem()
    return BrowserSetupError(problem).tool_message if problem else None


def _execution_context(kwargs: dict[str, Any]) -> tuple[str, str | None]:
    thread_id = kwargs.pop("_thread_id", None)
    project_id = kwargs.pop("_thread_project_id", None)
    kwargs.pop("_host_access_turn_identity", None)
    if not isinstance(thread_id, str) or not thread_id:
        raise PermissionError("browser tool requires exact thread identity")
    return thread_id, project_id


class BrowserOwnerError(Exception):
    """A failure from the browser session owner, with its existing tool text and whether the command may have acted."""

    def __init__(self, text: str, *, may_have_run: bool = True) -> None:
        super().__init__(text)
        self.text = text
        self.may_have_run = may_have_run


async def _run(args: list[str], *, thread_id: str, lease_id: str | None = None,
               timeout: int = _DEFAULT_TIMEOUT, show_window: bool | None = None,
               navigation_url: str | None = None, notice: bool = True) -> str:
    """Run through the one backend-owned opaque browser session owner."""
    try:
        return await _run_owned(
            args, thread_id=thread_id, lease_id=lease_id, timeout=timeout,
            show_window=show_window, navigation_url=navigation_url, notice=notice,
        )
    except BrowserOwnerError as exc:
        return exc.text


async def _run_owned(args: list[str], *, thread_id: str, lease_id: str | None = None,
                     timeout: int = _DEFAULT_TIMEOUT, show_window: bool | None = None,
                     navigation_url: str | None = None, notice: bool = True) -> str:
    """Run a browser command, preserving owner failures as exceptions.

    The one place a browser command's text goes back to an agent: its result and any error's text have every
    saved password blanked (C6, browser_output_blanking), once per command.
    """
    text, _ = await _run_owned_checked(args, thread_id=thread_id, lease_id=lease_id, timeout=timeout,
                                       show_window=show_window, navigation_url=navigation_url, notice=notice)
    return text


async def _run_owned_checked(args: list[str], *, thread_id: str, lease_id: str | None = None,
                             timeout: int = _DEFAULT_TIMEOUT, show_window: bool | None = None,
                             navigation_url: str | None = None, notice: bool = True,
                             trusted_check: Callable[[str], bool] | None = None) -> tuple[str, bool]:
    """Run the owner and expose only the blanked result and a trusted check's boolean."""
    err = _check_installed()
    if err:
        raise BrowserOwnerError(err, may_have_run=False)
    try:
        options: dict[str, Any] = {"navigation_url": navigation_url} if navigation_url is not None else {}
        if not notice:
            options["notice"] = False
        result = await PROCESS_OWNER.run_browser(
            thread_id, args, lease_id=lease_id, timeout=timeout, show_window=show_window, **options,
        )
    except (BrowserSessionCleanupError, BrowserSetupError) as exc:
        raise BrowserOwnerError(await _blanked(exc.tool_message), may_have_run=exc.may_have_run) from exc
    except BrowserSessionError as exc:
        raise BrowserOwnerError(await _blanked(f"Error: {exc}"), may_have_run=exc.may_have_run) from exc
    except Exception as exc:
        # The subcommand, the thread and the exception's type only: its message and traceback can quote page
        # text or a typed value, so neither reaches a log.
        log.error("browser command %s failed for thread %s: %s", args[0] if args else "", thread_id, type(exc).__name__)
        raise BrowserOwnerError(f"Error: {COMMAND_FAILED}") from exc
    checked = False
    if trusted_check is not None:
        try:
            checked = trusted_check(result)
        except Exception:  # noqa: BLE001 - a check failure may quote the raw address
            checked = False
    is_snapshot = bool(args and args[0] == "snapshot" and not result.startswith("Error:"))
    safe = await _blanked(result, snapshot=True) if is_snapshot else await _blanked(result)
    return safe, checked and safe != browser_output_blanking.UNCHECKED


async def _blanked(text: str, *, snapshot: bool = False) -> str:
    """The agent's copy of a command's text, with saved passwords blanked off the event loop."""
    if snapshot:
        return await asyncio.to_thread(browser_output_blanking.blank_output, text, snapshot=True)
    return await asyncio.to_thread(browser_output_blanking.blank_output, text)


async def _declare_person_step(thread_id: str, instruction: str) -> str:
    """Hand the current browser page to the person; a new page visit, or their ending the step, wakes the agent."""
    err = _check_installed()
    if err:
        return err
    try:
        await PROCESS_OWNER.browser_sessions().declare_person_step(thread_id, instruction)
    except (BrowserSessionCleanupError, BrowserSetupError) as exc:
        return exc.tool_message
    except BrowserSessionError as exc:
        return f"Error: {exc}"
    except Exception:
        log.exception("browser person-step declaration failed for thread %s", thread_id)
        return "Error: browser person step could not be opened. Stop automatic retries and inform the user if browser work remains blocked."
    return ("Person step opened: a task for it is in their Needs you list."
            f"{browser_control.seen_by_person(thread_id)} End your turn.")


class BrowserCloseTool(Tool):
    """Close the browser session."""

    name = "browser_close"
    description = (
        "Close the current browser session.\n\n"
        "USE THIS when:\n"
        "- Done with browser testing\n"
        "- Need to start fresh with a new session\n"
        "- Cleaning up after a test run"
    )
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }

    async def execute(self, **kwargs: Any) -> str:
        thread_id, _project_id = _execution_context(kwargs)
        try:
            return await PROCESS_OWNER.close_browser(thread_id, agent_close=True)
        except BrowserSessionCleanupError as exc:
            return exc.tool_message
        except BrowserSessionError as exc:
            return f"Error: {exc}"
        except Exception as exc:  # the type only: a chained error's text can quote what the page or CDP returned
            log.error("browser close failed for thread %s: %s", thread_id, type(exc).__name__)
            return "Error: browser cleanup could not be verified. Stop retrying browser tools and inform the user."


def browser_available() -> dict:
    """Return browser automation capability status.

    The version is checked on first use; this reports what resolve_native admits.
    """
    try:
        binary, problem = browser_cli.resolve_native(_AGENT_BROWSER_BIN)[0], None
    except BrowserIdentityError as exc:
        binary, problem = None, str(exc)
    return {
        "available": problem is None,
        "binary": binary,
        "tool": _AGENT_BROWSER_BIN,
        "install_hint": problem,
    }
