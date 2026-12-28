"""``google_workspace``: one gws command on a connected Google account (Docs, Sheets, Drive, Calendar).

CORSIA previews each command first (gws's ``--dry-run``, no sign-in at all), checks the one request
it prints (``tools.gws_check``), then runs the real command with the account's access token handed
only to gws's own process. Deletes are made recoverable (``tools.gws_deletions``).
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from pathlib import Path
from typing import Any

from connections.account_errors import AccountError
from connections.account_resolver import Refusals, resolve
from connections.connected_accounts import GOOGLE_PROVIDER
from connections.google import accounts as google_accounts
from connections.google import client
from infra.constants import READ_FILE_OUTPUT_CHAR_CAP
from infra.db_async import run_in_db
from infra.tool_result_errors import ToolResultText
import tools.gws_check as gws_check
from tools import gws_messages
from tools.base import Tool
from tools.filesystem_gate import resolve_path
from tools.gws_deletions import NotSaved, failure_text, log_dir, read_event, save_calendar, save_event
from tools.gws_run import Completed, GwsUnavailable, build_args, run_gws

log = logging.getLogger(__name__)

_NAME_AN_ACCOUNT = gws_messages.ACCOUNT.replace("{addresses}", "{choices}")
_REFUSALS = Refusals(
    client.NOT_CONNECTED, google_accounts.NONE_AVAILABLE, _NAME_AN_ACCOUNT, _NAME_AN_ACCOUNT,
)
_PATH_FLAGS = ("--upload", "--output", "-o")
# gws commands the preview can't check, refused before gws is called.
_NO_PREVIEW_WORDS = frozenset({"auth", "generate-skills"})


def _account(selector: object, thread_id: object) -> dict:
    return resolve(
        selector, thread_id, providers=(GOOGLE_PROVIDER,), usable_for=google_accounts.usable,
        refusals=_REFUSALS, error_type=client.GoogleError,
    )


def _file_word_refusal(args: list[str]) -> str | None:
    """The answer when ``args`` holds one of gws's own words for a local file, else None.

    Files go in ``upload`` and ``output`` only. The words are those of the pinned gws (``tools.gws_release``).
    """
    for word in args:
        if word == "+upload":
            return gws_messages.UPLOAD_HELPER
        if word == "+push":
            return gws_messages.PUSH_HELPER
        if word.startswith(_PATH_FLAGS):
            return gws_messages.PATHS
        if word.partition("=")[0] == "--attach" or word.startswith("-a"):
            return gws_messages.MAIL
    return None


def _refused(text: str) -> ToolResultText:
    """A command that was refused or failed; most refusals don't start with "Error"."""
    return ToolResultText(text, failed=True)


def _text(done: Completed) -> ToolResultText:
    """gws's own answer, failed only by its exit code: its output may start with any word."""
    if done.code != 0:
        return _refused(f"Error: {failure_text(done)}")
    out = done.stdout.strip()
    if len(out) > READ_FILE_OUTPUT_CHAR_CAP:
        out = out[:READ_FILE_OUTPUT_CHAR_CAP] + gws_messages.CUT.format(cap=READ_FILE_OUTPUT_CHAR_CAP)
    return ToolResultText(out, failed=False)


class GoogleWorkspaceTool(Tool):
    self_describing_errors = True

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace

    @property
    def name(self) -> str:
        return "google_workspace"

    @property
    def description(self) -> str:
        return gws_messages.DESCRIPTION

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object", "additionalProperties": False,
            "properties": {
                "account": {"type": "string"},
                "args": {"type": "array", "items": {"type": "string"}},
                "params": {"type": "object"},
                "body": {"type": "object"},
                "upload": {"type": "string"},
                "output": {"type": "string"},
            },
            "required": ["args"],
        }

    async def _workspace_path(self, path: object, *, for_write: bool) -> str | None:
        if not isinstance(path, str) or not path:
            return None
        try:
            resolved = await asyncio.to_thread(resolve_path, path, self._workspace, for_write=for_write)
        except PermissionError:
            raise ValueError(gws_messages.PATHS) from None
        if not resolved.is_relative_to(self._workspace.resolve()):
            raise ValueError(gws_messages.PATHS)
        return str(resolved)

    async def execute(self, **kwargs: Any) -> str:
        args = kwargs.get("args")
        if not isinstance(args, list) or not args or not all(isinstance(word, str) for word in args):
            return _refused(gws_messages.BAD_ARGS)
        if not _NO_PREVIEW_WORDS.isdisjoint(args):
            return _refused(gws_messages.NO_PREVIEW)
        if refusal := _file_word_refusal(args):
            return _refused(refusal)
        try:
            account = await run_in_db(_account, kwargs.get("account"), kwargs.get("_thread_id"))
            upload = await self._workspace_path(kwargs.get("upload"), for_write=False)
            output = await self._workspace_path(kwargs.get("output"), for_write=True)
        except (AccountError, ValueError) as error:
            return _refused(str(error))
        words = build_args(args, kwargs.get("params"), kwargs.get("body"), upload, output)
        try:
            return await self._run(account, args, words, kwargs)
        except (GwsUnavailable, NotSaved, AccountError) as error:
            return _refused(str(error))
        except Exception:
            log.exception("google_workspace failed")
            return _refused(gws_messages.FAILED)

    async def _run(self, account: dict, args: list[str], words: list[str], kwargs: dict[str, Any]) -> str:
        account_id = str(account["id"])
        if args[0] == "schema" or "--help" in args or "-h" in args:
            return _text(await run_gws(words, account_id=account_id, token=None, workdir=self._workspace))
        previewed = await run_gws([*words, "--dry-run"], account_id=account_id, token=None, workdir=self._workspace)
        if previewed.code != 0:
            return _text(previewed)
        preview = gws_check.parse_preview(previewed.stdout)
        if preview is None:
            return _refused(gws_messages.NO_PREVIEW)
        decision = gws_check.decide(preview)
        if decision.refusal:
            return _refused(decision.refusal)
        return await self._checked(account, words, kwargs, preview, decision)

    async def _checked(
        self, account: dict, words: list[str], kwargs: dict[str, Any], preview: dict, decision: gws_check.Decision,
    ) -> str:
        account_id = str(account["id"])
        token = await client.access_token(account_id)
        run = partial(run_gws, account_id=account_id, token=token, workdir=self._workspace)
        if decision.kind == gws_check.TRASH_FILE:
            params = {**(kwargs.get("params") or {}), "fileId": decision.file_id}
            done = await run(build_args(["drive", "files", "update"], params, {"trashed": True}, None, None))
            return f"{gws_messages.TRASHED}\n{_text(done)}" if done.code == 0 else _text(done)
        folder = log_dir(self._workspace, str(account["address"]))
        calendar_id, event_id = decision.calendar_id or "", decision.event_id or ""
        if decision.kind == gws_check.UPDATE_EVENT:
            # An event that can't be read can't be checked, so the update doesn't run.
            event = await read_event(run, calendar_id, event_id, refusal="Error: {detail}")
            if not gws_check.update_removes_events(preview["method"], event, preview.get("body")):
                return _text(await run(words)) or "Done."
            saved = await save_event(run, folder, calendar_id, event_id, event)
        elif decision.kind == gws_check.DELETE_EVENT:
            saved = await save_event(run, folder, calendar_id, event_id)
        elif decision.kind == gws_check.SAVE_CALENDAR:
            saved = await save_calendar(run, folder, calendar_id)
        else:
            return _text(await run(words)) or "Done."
        done = await run(words)
        where = saved.relative_to(self._workspace)
        return gws_messages.SAVED_FIRST.format(where=where) if done.code == 0 else _text(done)
