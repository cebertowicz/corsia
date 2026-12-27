"""A page's "Choose file", answered from the person's own device in the browser pane (#2852).

Chrome opens its file dialog on the host, where a pane on a phone or another computer never shows it. While a
pane is connected, its page connection intercepts the dialog instead: Chrome then tells this connection which
field asked, and the pane offers the person their own device's picker. Interception belongs to the connection
that asked for it, so it ends with the pane and an agent-only session behaves as before.

The picked files are written to a fresh folder under the browser's private runtime folder, which agent shells
cannot write, and handed to the field by path. A session's folders go when the session ends, or at the next startup
when this backend died first.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import BinaryIO, Callable, Sequence

from host_access import browser_executables, browser_launch
from host_access.browser_cdp import CdpClient
from host_access.browser_copy_sweep import clear_abandoned, lock_folder
from host_access.browser_domain import url_domain
from host_access.browser_session_state import BrowserSessionError

GONE = "The page isn’t waiting for a file. Press its button on the page to try again."
NOT_COPIED = "The file couldn’t be attached. Try again."
_FOLDER = "pane-uploads"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Chooser:
    """The field waiting for files: the newest one the page opened, as one pane's connection saw it."""

    id: str
    endpoint: str
    node: int
    multiple: bool


# Each connected pane (the Mac and a phone, say) runs its own watch and names its own chooser, so one pane's newer
# report never takes the field away from the pane whose person pressed.
_waiting: dict[str, dict[object, Chooser]] = {}


def _thread_root(thread_id: str) -> Path:
    # Thread ids arrive through a route; a digest keeps any id inside the uploads folder.
    name = hashlib.sha256(thread_id.encode()).hexdigest()[:24]
    root = browser_executables.runtime_root() / _FOLDER
    root.mkdir(mode=0o700, exist_ok=True)
    return root / name


@cache
def _in_use(root: Path) -> int:
    """Keep startup's sweep off this backend's picks: a shared lock on their folder, held until the process ends."""
    return lock_folder(root, exclusive=False)


def sweep_abandoned() -> int:
    """Remove files that a killed backend left behind, at backend startup; return how many chats' folders went."""
    return clear_abandoned(browser_launch.profile_root() / "runtime" / _FOLDER, "*", "pane upload")


async def watch(thread_id: str, endpoint: str, report: Callable[[dict], None]) -> None:
    """Intercept this page's file dialogs for as long as the pane's connection lasts."""
    pane = object()
    try:
        async with CdpClient(endpoint) as cdp:
            await _report_choosers(cdp, thread_id, endpoint, pane, report)
    finally:
        if (choosers := _waiting.get(thread_id)) is not None:
            choosers.pop(pane, None)
            if not choosers:
                _waiting.pop(thread_id, None)


async def _report_choosers(cdp: CdpClient, thread_id: str, endpoint: str, pane: object,
                           report: Callable[[dict], None]) -> None:
    await cdp.call("Page.enable")
    await cdp.call("Page.setInterceptFileChooserDialog", enabled=True)
    while True:
        event = json.loads(await cdp.socket.recv())
        if event.get("method") != "Page.fileChooserOpened" or not isinstance(params := event.get("params"), dict):
            continue
        node = params.get("backendNodeId")
        if not isinstance(node, int):
            continue  # Chrome names the field on every dialog a page opens from an input.
        chooser = Chooser(secrets.token_urlsafe(16), endpoint, node, params.get("mode") == "selectMultiple")
        _waiting.setdefault(thread_id, {})[pane] = chooser
        report({"type": "file_chooser", "id": chooser.id, "multiple": chooser.multiple,
                "domain": url_domain(await _frame_url(cdp, params.get("frameId"))),
                "accept": await _accept(cdp, node), "field": await _field_rect(cdp, node)})


async def _frame_url(cdp: CdpClient, frame_id: object) -> str | None:
    """The address of the frame whose field asked, so the pane names the site that receives the file."""
    try:
        tree = (await cdp.call("Page.getFrameTree")).get("frameTree")
    except BrowserSessionError:
        return None
    pending, top = [tree], None
    while pending:
        node = pending.pop()
        if not isinstance(node, dict) or not isinstance(frame := node.get("frame"), dict):
            continue
        top = top or frame.get("url")
        if frame.get("id") == frame_id:
            return frame.get("url")
        pending.extend(node.get("childFrames") or [])
    return top


async def _accept(cdp: CdpClient, node: int) -> str:
    """The field's own `accept` list, so the device's picker offers the same kinds of file."""
    try:
        flat = (await cdp.call("DOM.describeNode", backendNodeId=node)).get("node", {}).get("attributes") or []
    except BrowserSessionError:
        return ""
    attributes = dict(zip(flat[::2], flat[1::2]))
    accept = attributes.get("accept")
    return accept if isinstance(accept, str) else ""


async def _field_rect(cdp: CdpClient, node: int) -> dict | None:
    """The field's box in the page's CSS pixels, where the pane's computer surface points."""
    try:
        quad = (await cdp.call("DOM.getBoxModel", backendNodeId=node)).get("model", {}).get("border")
    except BrowserSessionError:
        return None
    if not isinstance(quad, list) or len(quad) != 8:
        return None
    xs, ys = quad[0::2], quad[1::2]
    return {"x": min(xs), "y": min(ys), "width": max(xs) - min(xs), "height": max(ys) - min(ys)}


async def attach(thread_id: str, chooser_id: str, files: Sequence[tuple[str | None, BinaryIO]]) -> list[str]:
    """Write the person's files and set them on the waiting field; returns the names the field now holds."""
    chooser = next((item for item in (_waiting.get(thread_id) or {}).values()
                    if secrets.compare_digest(item.id, chooser_id)), None)
    if chooser is None:
        raise BrowserSessionError(GONE)
    if not files or (not chooser.multiple and len(files) > 1):
        raise ValueError("This field takes one file")
    try:
        paths = await asyncio.to_thread(_write, thread_id, files)
    except (OSError, ValueError) as exc:  # A full disk, or a name the disk doesn't take. The field still waits.
        logger.warning("picked files not copied: %s", type(exc).__name__)
        raise ValueError(NOT_COPIED) from exc
    try:
        async with CdpClient(chooser.endpoint) as cdp:
            await cdp.call("DOM.setFileInputFiles", files=[str(path) for path in paths], backendNodeId=chooser.node)
    except (BrowserSessionError, OSError) as exc:
        shutil.rmtree(paths[0].parent.parent, ignore_errors=True)
        raise BrowserSessionError(GONE) from exc
    # The field has its files: every pane's report of that same dialog is answered; a newer field's stays.
    choosers = _waiting.get(thread_id) or {}
    for pane, item in list(choosers.items()):
        if (item.endpoint, item.node) == (chooser.endpoint, chooser.node):
            del choosers[pane]
    if not choosers:
        _waiting.pop(thread_id, None)
    return [path.name for path in paths]


def _write(thread_id: str, files: Sequence[tuple[str | None, BinaryIO]]) -> list[Path]:
    root = _thread_root(thread_id)
    _in_use(root.parent)
    root.mkdir(mode=0o700, exist_ok=True)
    upload = Path(tempfile.mkdtemp(prefix="upload-", dir=root))
    paths = []
    try:
        # Each file keeps its own name in its own folder, so two picks with one name both reach the page.
        for index, (name, stream) in enumerate(files):
            folder = upload / str(index)
            folder.mkdir(mode=0o700)
            base = Path(name or "").name
            path = folder / (base if base not in {"", ".", ".."} else "file")
            with path.open("wb") as out:
                shutil.copyfileobj(stream, out)
            paths.append(path)
    except BaseException:
        shutil.rmtree(upload, ignore_errors=True)
        raise
    return paths


def session_ended(thread_id: str) -> None:
    """Forget the waiting field and delete the session's uploaded files."""
    _waiting.pop(thread_id, None)
    try:
        root = _thread_root(thread_id)
    except OSError:
        return
    shutil.rmtree(root, ignore_errors=True)
