"""An agent's file upload: backend-owned copies of the files it names, and the check that the field is the page's own.

The agent-browser daemon opens the files it uploads outside the agent's sandbox. So the tool never hands it a path
the agent could still change: each file is opened once without following a link, checked to be a regular file, and
copied from that descriptor into a folder under the browser's socket root, which every agent sandbox denies
(browser_ports.sandbox_rules). Chrome reads an attached file when the page sends it, not when it is attached, so a
copy stays until the thread's browser closes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path

from host_access import browser_cli
from host_access.browser_cdp import CdpClient, RunCommand
from host_access.browser_dom_hit import isolated_context
from host_access.browser_ports import SOCKET_ROOT
from host_access.browser_session_state import BrowserSessionError

log = logging.getLogger(__name__)

NOT_TOP_DOCUMENT = (
    "Error: nothing was uploaded. browser_upload attaches files only to a file field in the page itself, so the "
    "site named in the reply is the one that receives them; this target isn't one (it may be inside a frame from "
    "another site, or not a file field). Take a new snapshot and use the page's own file field.")
_MARK = "data-corsia-upload-check"
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class StagedFile:
    """A backend-owned copy of one file the agent named."""

    copy: Path
    name: str
    size: int


def _staging_root() -> Path:
    from host_access import browser_identity

    browser_identity.ensure_private_dir(SOCKET_ROOT)
    root = SOCKET_ROOT / "uploads"
    root.mkdir(mode=0o700, exist_ok=True)
    return root


def _thread_dir(thread_id: str) -> Path:
    return _staging_root() / hashlib.sha256(thread_id.encode()).hexdigest()[:24]


def stage(thread_id: str, fd: int, name: str) -> StagedFile:
    """Copy one already-opened regular file into this thread's staging folder, keeping its base name.

    Takes ownership of ``fd``. Each copy gets its own folder, so two files with the same name never collide.
    """
    try:
        thread_dir = _thread_dir(thread_id)
        thread_dir.mkdir(mode=0o700, exist_ok=True)
        folder = thread_dir / secrets.token_hex(8)
        folder.mkdir(mode=0o700)
        copy = folder / name
        size = 0
        with os.fdopen(fd, "rb") as source:
            fd = -1
            target = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(target, "wb") as sink:
                while chunk := source.read(_CHUNK):
                    sink.write(chunk)
                    size += len(chunk)
        return StagedFile(copy=copy, name=name, size=size)
    finally:
        if fd >= 0:
            os.close(fd)


def drop_thread(thread_id: str) -> None:
    """Delete the thread's staged copies once its browser has closed."""
    try:
        path = SOCKET_ROOT / "uploads" / hashlib.sha256(thread_id.encode()).hexdigest()[:24]
        shutil.rmtree(path, ignore_errors=True)
    except Exception:  # noqa: BLE001 - cleanup never fails a close
        log.warning("browser upload copies could not be removed for a closed browser")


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


async def require_top_document_field(run: RunCommand, endpoint: str, selector: str) -> None:
    """Refuse unless the agent's target is a file field in the page's top document.

    Every file field of the top document (open shadow roots included, frames not) is marked with a one-time token
    from a world of ours, then agent-browser reads the target's mark the way its upload will resolve the target.
    Only the top document's own file fields carry the token, so a field in a frame, or a target that isn't a file
    field, reads none. The marks are removed before the upload runs.
    """
    token = secrets.token_hex(16)
    async with CdpClient(endpoint) as cdp:
        context = await isolated_context(cdp)
        await _call(cdp, context, _MARK_FIELDS, token)
        try:
            result = await run(("get", "attr", selector, _MARK), 10)
        finally:
            await _call(cdp, context, _UNMARK_FIELDS)
    if read_attribute(result) != token:
        raise BrowserSessionError(NOT_TOP_DOCUMENT.removeprefix("Error: "))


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
