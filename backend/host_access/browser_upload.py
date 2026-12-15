"""An agent's file upload: backend-owned copies of the files it names, and the check that the field is the page's own.

The agent-browser daemon opens the files it uploads outside the agent's sandbox. So the tool never hands it a path
the agent could still change: each file is opened once without following a link, checked to be a regular file, and
copied from that descriptor into a folder inside this backend's own browser socket folder, under the socket root that
every agent sandbox denies (browser_ports.sandbox_rules). Chrome reads an attached file when the page sends it, not
when it is attached, so a copy stays until the thread's browser closes; a refused or failed call removes its own
copies at once. If the backend stops without closing its browsers, the next backend's dead-owner sweep
(browser_orphan.close_dead_sessions) closes those browsers and removes this folder with them.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path

from websockets.exceptions import WebSocketException

from host_access import browser_cli
from host_access.browser_cdp import CdpClient, RunCommand, loader_id, page_endpoint
from host_access.browser_dom_hit import isolated_context
from host_access.browser_domain import url_domain
from host_access.browser_session_state import BrowserSessionError
from infra.product_events import emit_product_event

log = logging.getLogger(__name__)

NOT_TOP_DOCUMENT = (
    "Error: nothing was uploaded. browser_upload attaches files only to a file field in the page itself, so the "
    "site named in the reply is the one that receives them; this target isn't one (it may be inside a frame from "
    "another site, or not a file field; a CSS selector also doesn't reach a field inside a page component). Take a "
    "new snapshot and use the page's own file field: its ref, or, for a hidden field not inside a component, a CSS "
    "selector such as 'input[type=file]'.")
NO_WEBSITE = "Error: nothing was uploaded. The current page isn't a website (it has no address to upload to)."
_MARK = "data-corsia-upload-check"
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Landing:
    """The document the top-document check marked: its loader (which document) and its address."""

    loader: str
    url: str


@dataclass(frozen=True)
class StagedFile:
    """A backend-owned copy of one file the agent named."""

    copy: Path
    name: str
    size: int


STAGING_FOLDER = "uploads"


def _owner_dir() -> Path:
    """This backend's own browser socket folder, which the dead-owner sweep clears once this backend is gone."""
    from host_access.processes import PROCESS_OWNER

    return PROCESS_OWNER.browser_sessions().socket_dir


def _thread_dir(thread_id: str) -> Path:
    return _owner_dir() / STAGING_FOLDER / hashlib.sha256(thread_id.encode()).hexdigest()[:24]


def stage(thread_id: str, fd: int, name: str) -> StagedFile:
    """Copy one already-opened regular file into this thread's staging folder, keeping its base name.

    Takes ownership of ``fd``. Each copy gets its own folder, so two files with the same name never collide.
    """
    try:
        from host_access import browser_identity

        thread_dir = _thread_dir(thread_id)
        # Each level is made 0700 and checked to be our own real folder, never a link someone left in its place.
        for level in (thread_dir.parent.parent, thread_dir.parent, thread_dir):
            browser_identity.ensure_private_dir(level)
        folder = thread_dir / secrets.token_hex(8)
        folder.mkdir(mode=0o700)
        copy = folder / name
        size = 0
        try:
            with os.fdopen(fd, "rb") as source:
                fd = -1
                target = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                with os.fdopen(target, "wb") as sink:
                    while chunk := source.read(_CHUNK):
                        sink.write(chunk)
                        size += len(chunk)
        except BaseException:
            _remove(folder, "a copy that failed")
            raise
        return StagedFile(copy=copy, name=name, size=size)
    finally:
        if fd >= 0:
            os.close(fd)


def discard(staged: list[StagedFile]) -> None:
    """Delete the copies a refused or failed call made; the browser never got them."""
    for item in staged:
        _remove(item.copy.parent, "a refused upload")


def drop_thread(thread_id: str) -> None:
    """Delete the thread's staged copies once its browser has closed."""
    from host_access.processes import ProcessOwnerError

    try:
        path = _thread_dir(thread_id)
    except ProcessOwnerError:
        log.info("no browser owner, so no upload copies to remove for a closed browser")
        return
    _remove(path, "a closed browser")


def drop_owner(owner_dir: Path) -> None:
    """Delete a dead backend's staged copies; its browsers are already closed."""
    _remove(owner_dir / STAGING_FOLDER, "a backend that stopped")


def _remove(path: Path, whose: str) -> None:
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        return
    except OSError as error:  # cleanup never fails the call or the close it follows
        log.warning("browser upload copies could not be removed for %s: %s", whose, type(error).__name__)


_MARK_FIELDS = """(token) => {
  const marked = [];
  const visit = (root) => {
    for (const field of root.querySelectorAll('input[type=file]')) { field.setAttribute(%s, token); marked.push(field); }
    for (const host of root.querySelectorAll('*')) { if (host.shadowRoot) visit(host.shadowRoot); }
  };
  visit(document);
  return marked.length;
}""" % json.dumps(_MARK)
_UNMARK_FIELDS = """() => {
  const visit = (root) => {
    for (const field of root.querySelectorAll('[%s]')) field.removeAttribute(%s);
    for (const host of root.querySelectorAll('*')) { if (host.shadowRoot) visit(host.shadowRoot); }
  };
  visit(document);
  return true;
}""" % (_MARK, json.dumps(_MARK))


async def require_top_document_field(run: RunCommand, endpoint: str, selector: str, timeout: float,
                                    thread_id: str) -> Landing:
    """Refuse unless the agent's target is a file field in the page's top document, and return that document.

    Every file field of the top document (open shadow roots included, frames not) is marked with a one-time token
    from a world of ours, then agent-browser reads the target's mark the way its upload will resolve the target.
    Only the top document's own file fields carry the token, so a field in a frame, or a target that isn't a file
    field, reads none. The marks are removed before the upload runs. The document is read on the same connection
    just before marking, so the site the reply names is the one whose fields were checked; landed() confirms it
    still is once the upload ran.
    """
    token = secrets.token_hex(16)
    async with CdpClient(endpoint) as cdp:
        landing = _landing(await cdp.call("Page.getFrameTree"))
        if url_domain(landing.url) is None:
            await asyncio.to_thread(emit_product_event, "browser_pane", "agent_upload_refused", thread_id=thread_id,
                                    properties={"reason": "no_website"})
            raise BrowserSessionError(NO_WEBSITE.removeprefix("Error: "))
        context = await isolated_context(cdp)
        await _call(cdp, context, _MARK_FIELDS, token)
        try:
            result = await run(("get", "attr", selector, _MARK), timeout)
        finally:
            await _call(cdp, context, _UNMARK_FIELDS)
    if read_attribute(result) != token:
        await asyncio.to_thread(emit_product_event, "browser_pane", "agent_upload_refused", thread_id=thread_id,
                                properties={"reason": "not_top_document"})
        raise BrowserSessionError(NOT_TOP_DOCUMENT.removeprefix("Error: "))
    return landing


async def landed(run: RunCommand, checked: Landing) -> str:
    """The upload's result for the tool: the checked document's address, and the address now showing if it changed.

    Read right after the upload on the page agent-browser shows then, resolved again because that is the page it
    uploaded into, and a popup the checked page opened can have become it. The same document still showing means the
    files went to the checked page's field; a different one (the page moved, or the popup is now the one shown) means
    the reply can't say which received them. A page that can't be resolved or read can't confirm the document either,
    so it reports no address now.
    """
    try:
        async with CdpClient(await page_endpoint(run)) as cdp:
            now = _landing(await cdp.call("Page.getFrameTree"))
    except (BrowserSessionError, OSError, TimeoutError, WebSocketException):
        return json.dumps({"url": checked.url, "now": None})
    if now.loader and now.loader == checked.loader:
        return json.dumps({"url": checked.url})
    return json.dumps({"url": checked.url, "now": now.url})


def _landing(tree: dict) -> Landing:
    url = ((tree.get("frameTree") or {}).get("frame") or {}).get("url")
    return Landing(loader_id(tree), url if isinstance(url, str) else "")


async def _call(cdp: CdpClient, context: int, function: str, *arguments: str) -> None:
    expression = f"({function})({', '.join(json.dumps(value) for value in arguments)})"
    outcome = await cdp.call("Runtime.evaluate", expression=expression, contextId=context, returnByValue=True,
                             silent=True)
    if "exceptionDetails" in outcome:
        raise BrowserSessionError("This page couldn't be checked")


def read_attribute(result: browser_cli.CommandResult) -> str | None:
    """The attribute value agent-browser reported, or None for a failure or an absent attribute."""
    if result.returncode:
        return None
    payload = browser_cli.json_object(result.stdout)
    if payload.get("success") is False:
        return None
    data = payload.get("data")
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        for key in ("value", "result"):
            if isinstance(data.get(key), str):
                return data[key]
    return None
