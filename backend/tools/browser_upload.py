"""browser_upload: attach files the agent can read to a file field on the page in its browser."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from host_access import browser_cli
from host_access.browser_domain import url_domain
from tools.base import Tool
from tools.browser_runtime import _execution_context, _run
from tools.filesystem_effects import FilesystemBindingError, _validate_regular_file, bound_parent
from tools.filesystem_gate import _resolve_path_for_action

_UPLOAD_TIMEOUT = 60


class BrowserUploadTool(Tool):
    """Attach workspace files to a page's file field."""

    name = "browser_upload"
    description = (
        "Attach one or more files you can read to a file upload field on the current browser page, as if picked "
        "in its file chooser. The field must be in the page itself, not inside a frame. The reply names each file, "
        "its size and the site it was attached to. Attaching hands the files to that site, so attach only what "
        "the task needs.\n\n"
        "Get the field's ref from browser_snapshot (e.g. @e12); a page that styles its upload button often keeps "
        "the real field hidden, so a CSS selector such as 'input[type=file]' also works, except on a page where a "
        "saved login was filled, which takes a ref."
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
        for path in paths:
            try:
                authorized = await _resolve_path_for_action(
                    tool=self, tool_name=self.name, params={"path": path}, path=path,
                    workspace=self._workspace, allowed_dir=self._allowed_dir,
                    thread_id=thread_id, project_id=project_id, fence=fence,
                )
                staged.append(await asyncio.to_thread(_stage_one, thread_id, authorized.resolved))
            except FileNotFoundError:
                return f"Error: nothing was uploaded. File not found: {path}"
            except FilesystemBindingError:
                # Before PermissionError, its base: a link, a swap or a non-file, not the scope refusal.
                return f"Error: nothing was uploaded. Not a regular file you can read: {path}"
            except PermissionError as exc:
                return f"Error: nothing was uploaded. {exc}"
            except OSError:
                return f"Error: nothing was uploaded. Not a regular file you can read: {path}"
        address = await _run(["get", "url"], thread_id=thread_id, notice=False)
        if address.startswith("Error"):
            return address
        site = url_domain(browser_cli.rendered_field(address, "url"))
        if site is None:
            return "Error: nothing was uploaded. The current page isn't a website (it has no address to upload to)."
        result = await _run(["upload", selector, *(str(item.copy) for item in staged)], thread_id=thread_id,
                            timeout=_UPLOAD_TIMEOUT)
        if result.startswith("Error"):
            return result
        attached = "; ".join(f"{item.name} ({_size(item.size)})" for item in staged)
        return f"Attached to {site}: {attached}."


def _stage_one(thread_id: str, path: Path):
    """Open the authorized path once, without following a link, and copy that open file for the browser."""
    from host_access import browser_upload

    with bound_parent(path) as parent:
        # O_NONBLOCK: opening a named pipe must not wait for a writer; a regular file reads the same.
        fd = parent.open_file(os.O_RDONLY | os.O_NONBLOCK)
        try:
            _validate_regular_file(fd, path, writable=False)
        except BaseException:
            os.close(fd)
            raise
        return browser_upload.stage(thread_id, fd, path.name)


def _size(size: int) -> str:
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"
