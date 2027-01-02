"""An agent's script, run over the checked tab's own connection, in the document CORSIA checked and no other.

agent-browser isn't asked to run it, so the answer is put in agent-browser's own form: what the agent reads, and the
address the saved-login fill's marks read (browser_fill_marks), don't depend on which of the two ran a script.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from websockets.exceptions import WebSocketException

from host_access.browser_cdp import CdpClient, loader_id
from host_access.browser_cdp_frames import PAGE_CHECK_FAILED
from host_access.browser_cli import CommandResult
from host_access.browser_session_state import BrowserSessionError, CdpCallError, nothing_sent

# Chrome's own words. For a script that had started when its document went, or its tab closed:
_TAB_GONE = "Inspected target navigated or closed"
# For a script whose document had gone before it ran; the second while Chrome keeps that document's page for Back.
_DOCUMENT_GONE = ("uniqueContextId not found", "Cannot find context with specified id")


async def run(owner: Any, runtime: Any, endpoint: str, script: str, *, document: str | None, lease_id: str | None,
              timeout: float) -> CommandResult:
    """Run one script as the session's command: admitted, counted and one at a time, like any other.

    ``document`` is the checked document's loader id: once the tab shows another, the script is refused and never runs.
    None is for browser_open's own move only, which CORSIA writes, reads nothing and may leave a page that is moving.
    """
    owner._active_commands += 1
    try:
        async with runtime.command_lock:
            with nothing_sent():
                owner._assert_admitted(runtime, lease_id)
            return await _evaluate(endpoint, script, document, timeout)
    finally:
        owner._active_commands -= 1


async def _evaluate(endpoint: str, script: str, document: str | None, timeout: float) -> CommandResult:
    connected = started = False
    answer: dict | None = None
    address: str | None = None
    try:
        # No size limit on the answer: agent-browser sets none, and what the agent reads is cut to length later. Connecting has
        # the command's own time.
        async with asyncio.timeout(timeout), CdpClient(endpoint, max_size=None, open_timeout=None) as tab:
            connected = True
            where = {} if document is None else {"uniqueContextId": await _context(tab, document)}
            started = True
            answer = await tab.call("Runtime.evaluate", expression=script, returnByValue=True, awaitPromise=True, **where)
            address = await _address(tab)
    except CdpCallError as exc:
        if not started or exc.reason in _DOCUMENT_GONE:
            raise _never_ran() from exc
        return _failed(f"CDP error (Runtime.evaluate): {exc.reason}")
    except (OSError, TimeoutError, WebSocketException) as exc:
        if answer is None:  # Once the script has answered, its answer stands, whether or not the address could be read in time.
            if connected and isinstance(exc, TimeoutError):
                return CommandResult(-1, "", "", timed_out=True)
            if not started:
                raise _never_ran() from exc
            return _failed(f"CDP error (Runtime.evaluate): {_TAB_GONE}")
    if isinstance(thrown := answer.get("exceptionDetails"), dict):
        error = thrown.get("exception")
        said = error.get("description") if isinstance(error, dict) else None
        return _failed(f"Evaluation error: {said or thrown.get('text')}")
    value = (answer.get("result") or {}).get("value")
    return CommandResult(0, json.dumps({"success": True, "data": {"origin": address, "result": value}}), "")


async def _context(tab: CdpClient, document: str) -> str:
    """Chrome's id for the page's own script context in ``document``; refused when the tab shows another document.

    The id is never used again: once the document goes, a script sent for it gets an error, not the next document. The
    contexts are read before the document is, so a document that arrives in between is refused, not taken for this one.
    """
    contexts: dict[object, str] = {}
    enabled = await tab.send("Runtime.enable")  # Chrome names every context that exists before it answers.
    while (said := json.loads(await tab.socket.recv())).get("id") != enabled:
        if said.get("method") == "Runtime.executionContextCreated":
            context = said["params"]["context"]
            if (frame := context.get("auxData") or {}).get("isDefault"):
                contexts[frame.get("frameId")] = context["uniqueId"]
    tree = await tab.call("Page.getFrameTree")
    context_id = contexts.get(tree["frameTree"]["frame"]["id"])
    if not document or context_id is None or loader_id(tree) != document:
        raise _never_ran()
    return context_id


async def _address(tab: CdpClient) -> str | None:
    """The tab's address once the script has run, from Chrome and not from the page; None when the tab has gone."""
    try:
        return (await tab.call("Target.getTargetInfo")).get("targetInfo", {}).get("url")
    except (CdpCallError, WebSocketException):
        return None


def _failed(error: str) -> CommandResult:
    return CommandResult(1, json.dumps({"success": False, "error": error}), "")


def _never_ran() -> BrowserSessionError:
    error = BrowserSessionError(PAGE_CHECK_FAILED)
    error.may_have_run = False
    return error
