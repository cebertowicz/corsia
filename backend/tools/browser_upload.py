"""browser_upload: attach files the agent can read to a file field on the page in its browser."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from host_access import browser_cli
from host_access.browser_domain import url_domain
from infra.product_events import emit_product_event
from tools.base import Tool
from tools.browser_runtime import _execution_context, _run
from tools.filesystem_effects import FilesystemBindingError, _validate_regular_file, bound_parent
from tools.filesystem_gate import _resolve_path_for_action

log = logging.getLogger(__name__)


class BrowserUploadTool(Tool):
    """Attach workspace files to a page's file field."""

    name = "browser_upload"
    description = (
        "Attach one or more files you can read to a file upload field on the current browser page, as if picked "
        "in its file chooser. The field must be in the page itself, not inside a frame. The reply names each file, "
        "its size and the site it was attached to. Attaching hands the files to that site, so attach only what "
        "the task needs.\n\n"
        "Get the field's ref from browser_snapshot (e.g. @e12); a page that styles its upload button often keeps "
        "the real field hidden, so a CSS selector such as 'input[type=file]' also works, except for a field inside "
        "a page component (a shadow root), which a CSS selector doesn't reach, and on a page where a saved login "
        "was filled: both take a ref."
    )
    parameters = {
        "type": "object",
        "properties": {
            "selector": {"type": "string", "description": "The file field's ref from snapshot (e.g. '@e12') or a CSS selector"},
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "description": "Files to attach: absolute paths, or relative to your workspace",
            },
        },
        "required": ["selector", "paths"],
    }

    def __init__(self, workspace: Path | None = None, allowed_dir: Path | None = None):
        self._workspace = workspace
        self._allowed_dir = allowed_dir

    async def execute(self, selector: Any = None, paths: Any = None, **kwargs: Any) -> str:
        fence = kwargs.pop("_host_access_fence", None)
        thread_id, project_id = _execution_context(kwargs)
        if not isinstance(selector, str) or not selector.strip() or selector.startswith("-"):
            return "Error: browser_upload needs the file field's ref or selector."
        if (not isinstance(paths, list) or not paths or
                not all(isinstance(path, str) and path.strip() for path in paths)):
            return "Error: browser_upload needs paths: a list of one or more files."
        from host_access import browser_upload

        staged: list[browser_upload.StagedFile] = []
        try:
            for path in paths:
                refusal = await self._stage(path, thread_id, project_id, fence, staged)
                if refusal is not None:
                    await asyncio.to_thread(browser_upload.discard, staged)
                    return refusal
            result = await _run(["upload", selector, *(str(item.copy) for item in staged)], thread_id=thread_id)
        except BaseException:
            await asyncio.to_thread(browser_upload.discard, staged)
            raise
        landing = _landing(result)
        if landing is None:
            # Only attach() answers with a landing. Anything else is an error, an answer withheld by blanking (whose
            # files may have been attached), or one no path gives: none of them confirms an attach.
            await asyncio.to_thread(browser_upload.discard, staged)
            return result if result.startswith("Error") else _unconfirmed(result)
        # Copies stay from here on: Chrome reads an attached file only when the page sends it.
        await _event(thread_id, "agent_upload_attached", files=len(staged))
        attached = "; ".join(f"{item.name} ({_size(item.size)})" for item in staged)
        return _reply(landing, result.partition("\n")[2], attached)

    async def _stage(self, path: str, thread_id: str, project_id: Any, fence: Any, staged: list) -> str | None:
        """Copy one file the caller may read into ``staged``, or return why nothing will be uploaded."""
        try:
            authorized = await _resolve_path_for_action(
                tool=self, tool_name=self.name, params={"path": path}, path=path,
                workspace=self._workspace, allowed_dir=self._allowed_dir,
                thread_id=thread_id, project_id=project_id, fence=fence,
            )
            # Open, check and copy in one worker thread, so a cancelled call can't leave the file's descriptor open.
            staged.append(await asyncio.to_thread(_open_and_stage, thread_id, authorized.resolved))
        except _CopyFailed:
            log.exception("browser upload could not copy a file for the browser")
            return await _refused(thread_id, "copy_failed",
                                  "The file couldn't be copied for the browser on this computer; try again shortly.")
        except FileNotFoundError:
            return await _refused(thread_id, "file_not_found", f"File not found: {path}")
        except FilesystemBindingError:
            # Before PermissionError, its base: a link, a swap or a non-file, not the scope refusal.
            return await _refused(thread_id, "not_a_regular_file", f"Not a regular file you can read: {path}")
        except PermissionError as exc:
            return await _refused(thread_id, "out_of_scope", str(exc))
        except OSError:
            return await _refused(thread_id, "not_a_regular_file", f"Not a regular file you can read: {path}")
        return None


def _landing(result: str) -> dict | None:
    """attach()'s landing on the result's first line, ``{"url": str}`` with an optional ``"now"`` (str or None),
    or None for any other result, which never reads as an attach or a page that changed (#3830)."""
    landing = browser_cli.json_object(result.partition("\n")[0])
    if not isinstance(landing.get("url"), str) or not isinstance(landing.get("now", ""), (str, type(None))):
        return None
    return landing


def _unconfirmed(result: str) -> str:
    """An answer that is neither attach()'s landing nor an error says so, rather than reading as an attach (#3830)."""
    said = f"\nThe browser answered: {result.strip()}" if result.strip() else ""
    return ("Error: the browser's answer to the upload isn't one that confirms the files were attached. "
            f"Check the file field on the page before going on.{said}")


def _reply(landing: dict, rest: str, attached: str) -> str:
    """Name the site whose field received the files: the document the upload checked and attached to (attach())."""
    site = url_domain(landing["url"])
    note = f"\n{rest}" if rest else ""
    if site is not None and "now" not in landing:
        return f"Attached to {site}: {attached}.{note}"
    now = url_domain(landing.get("now"))
    after = f"it now shows {now}" if now else "what it shows now couldn't be read"
    return (f"Attached {attached} to the field checked on {site or 'an unknown site'}, but the page changed as they "
            f"were attached ({after}). Check the page before going on.{note}")


async def _refused(thread_id: str, reason: str, message: str) -> str:
    await _event(thread_id, "agent_upload_refused", reason=reason)
    return f"Error: nothing was uploaded. {message}"


async def _event(thread_id: str, action: str, **properties: Any) -> None:
    await asyncio.to_thread(emit_product_event, "browser_pane", action, thread_id=thread_id, properties=properties)


class _CopyFailed(Exception):
    """The backend's own copy failed (a full disk, an unwritable folder), not the agent's file."""


def _open_and_stage(thread_id: str, path: Path):
    """Open the authorized path once and copy that open file for the browser; stage() closes the descriptor."""
    from host_access import browser_upload

    fd = _open_one(path)
    try:
        return browser_upload.stage(thread_id, fd, path.name)
    except Exception as exc:
        raise _CopyFailed from exc


def _open_one(path: Path) -> int:
    """Open the authorized path once, without following a link, and check it is a regular file."""
    with bound_parent(path) as parent:
        # O_NONBLOCK: opening a named pipe must not wait for a writer; a regular file reads the same.
        fd = parent.open_file(os.O_RDONLY | os.O_NONBLOCK)
        try:
            _validate_regular_file(fd, path, writable=False)
        except BaseException:
            os.close(fd)
            raise
        return fd


def _size(size: int) -> str:
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"
