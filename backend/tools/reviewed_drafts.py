"""Provider-neutral storage for person-reviewed outbound draft documents."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
import uuid
import weakref
from pathlib import Path
from typing import Any

from loguru import logger

from core.workspace_layout import resolve_project_root, resolve_thread_working_root, resolve_workspace_root
from doceditor.document_scope import revision as document_revision
from infra import config
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db
from tools import draft_reads
from tools.action_drafts import create_draft, record_draft
from tools.action_gate import _read_bytes
from tools.filesystem import WriteFileTool


PROJECT_UNAVAILABLE = "The project's folder is unavailable, so the draft was not saved."
OUTSIDE_WORKSPACE = "The draft's folder is outside the workspace, so it was not saved."
NO_OPEN_DRAFT = "There is no open draft with that id in this conversation."
OTHER_ACCOUNT = (
    "This draft was written from {address}. To use another account, save a new draft "
    "(omit draft_id) with that account_id and show the person."
)
CHANGED_WHILE_SAVING = "The draft changed while it was being saved, so it is not recorded. Save it again."
FILE_UNREADABLE = "Not saved: the draft's file could not be read, so nothing was written."


class DraftStorageRefused(ValueError):
    """A safe refusal from reviewed-draft storage."""


# Weak, so a draft's lock goes once no save or send holds or waits on it. In-process: the server runs one event loop.
_draft_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def draft_lock(draft_id: str) -> asyncio.Lock:
    """One draft's lock: an agent's save and the person's Send now of that draft never interleave.

    Send now holds it from comparing the file to the screen until the send settles, and a save holds it from its open
    check until it records, so the bytes the send claims -- and records as the row's ``recorded_revision`` -- are the
    bytes the person saw and the record names.
    """
    return _draft_locks.setdefault(draft_id, asyncio.Lock())


def _workspace_root() -> Path:
    return resolve_workspace_root(config.WORKSPACE)


def draft_target(row: dict[str, Any] | None) -> dict[str, Any]:
    try:
        value = json.loads((row or {}).get("target_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def working_root(thread_id: str) -> Path:
    workspace = _workspace_root()
    db = get_db()
    try:
        row = db.execute("SELECT project_id FROM threads WHERE id=?", (thread_id,)).fetchone()
        project_id = row["project_id"] if row else None
        scope = resolve_project_root(workspace, project_id, db=db) if project_id else workspace
    finally:
        db.close()
    if scope is None:
        raise DraftStorageRefused(PROJECT_UNAVAILABLE)
    try:
        return resolve_thread_working_root(scope, thread_id)
    except ValueError as exc:
        raise DraftStorageRefused(PROJECT_UNAVAILABLE) from exc


def _relative(path: Path) -> str:
    relative = os.path.relpath(path.resolve(), _workspace_root())
    if relative == ".." or relative.startswith(f"..{os.sep}"):
        raise DraftStorageRefused(OUTSIDE_WORKSPACE)
    return relative


def _draft_path(
    thread_id: str, existing: dict[str, Any] | None, prefix: str, kind: str, extension: str,
) -> tuple[Path, str]:
    """Resolve (blocking: database and filesystem) where a draft is written."""
    if existing:
        path = _workspace_root() / str(existing["path"])
    else:
        path = working_root(thread_id) / prefix / f"{kind}-{uuid.uuid4().hex[:12]}{extension}"
    return path, _relative(path)


def open_draft(thread_id: str, draft_id: str, kind: str, *, db: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    conn = db if db is not None else get_db()
    try:
        row = conn.execute(
            "SELECT id,path,state,target_json,recorded_revision FROM action_drafts WHERE id=? AND thread_id=? AND kind=?",
            (draft_id, thread_id, kind),
        ).fetchone()
        return dict(row) if row else None
    finally:
        if db is None:
            conn.close()


def draft_record_at(path: Path, kind: str, *, db: sqlite3.Connection) -> dict[str, Any] | None:
    """The newest draft record of this kind for a workspace file, in any state."""
    relative = os.path.relpath(path.resolve(), _workspace_root().resolve())
    row = db.execute(
        "SELECT id,thread_id,path,state,target_json,recorded_revision FROM action_drafts"
        " WHERE kind=? AND path=? ORDER BY created_at DESC LIMIT 1",
        (kind, relative),
    ).fetchone()
    return dict(row) if row else None


def settle_review(artifact_id: str | None, woken: list[str], *, source: str, **outcome: Any) -> bool | None:
    """Settle every open review request on a draft's document: the one place a draft's closing does it.

    ``outcome`` is ``clear_attention``'s: ``outcome="answer", verdict=..., note=...`` for the person's Send now or
    Don't send, ``outcome="supersede", reason=...`` for an agent's withdrawal. ``woken`` collects the threads the
    settle woke, for ``drive_threads``. True: settled. None: no request was open (``ask_stale``), or the file is not
    registered (``artifact_id`` is None). False: the settle failed and was logged; the caller tells the agent, because
    the draft's own outcome is already stored and a leftover request would show in the person's list.
    """
    if artifact_id is None:
        return None
    from doceditor.review_bar import AnswerRefused
    from registry.attention import clear_attention

    try:
        clear_attention(artifact_id, drives=woken, **outcome)
    except AnswerRefused as exc:
        if exc.code == "ask_stale":
            return None
        logger.warning("{} artifact={}: the review settle was refused ({})", source, artifact_id, exc.code)
        return False
    except Exception:  # noqa: BLE001 - the draft's outcome is already stored; only the review settle failed
        logger.exception("{} artifact={}: settling the review failed", source, artifact_id)
        return False
    return True


async def settle_review_and_drive(artifact_id: str | None, *, source: str, **outcome: Any) -> bool | None:
    """``settle_review`` on the DB pool, then drive the threads it woke; the result is ``settle_review``'s."""
    woken: list[str] = []
    settled = await run_in_db(settle_review, artifact_id, woken, source=source, **outcome)
    if woken:
        from plans.public import drive_threads

        await drive_threads(woken)
    return settled


def draft_at(path: Path, kind: str, *, db: sqlite3.Connection) -> dict[str, Any] | None:
    """The open draft record of this kind for a workspace file: the one source for whether a file is an open draft."""
    row = draft_record_at(path, kind, db=db)
    return row if row and row["state"] == "open" else None


def checked_open_draft(thread_id: str, draft_id: object, kind: str, account_id: str) -> dict[str, Any] | None:
    if draft_id is None:
        return None
    row = open_draft(thread_id, str(draft_id), kind)
    if row is None or row["state"] != "open":
        raise DraftStorageRefused(NO_OPEN_DRAFT)
    bound = draft_target(row).get("account_id")
    if bound not in (None, account_id):
        raise DraftStorageRefused(OTHER_ACCOUNT.format(address=draft_target(row).get("account") or "another account"))
    return row


def _unread_change_refusal(path: str, data: bytes) -> str:
    return (
        f"Not saved: this draft changed since you last read it, maybe by the person. "
        f"{draft_reads.how_to_read(path, data)}, keep what they changed, then save again with this draft_id."
    )


def _changed_while_saving(path: str, data: bytes) -> str:
    """An open draft's words: what is there now is a version the agent never read, so its next save needs a read."""
    return (
        f"The draft changed while it was being saved, so it is not recorded. "
        f"{draft_reads.how_to_read(path, data)}, keep what changed, then save again with this draft_id."
    )


def _refuse_unread_change(thread_id: str, existing: dict[str, Any], path: Path, relative: str) -> None:
    """Refuse a save that would write over a change the agent never read. Blocking; runs inside the draft
    lock and before anything is written.

    The comparison names the one version the agent knows: the bytes it last READ of the file in this
    process (``tools.draft_reads``), else the draft's recorded revision. The document's current text is
    the live editor's settled text when the draft is open there, else the file. A missing file holds no
    edit and is written back; a file that exists but can't be read is refused with its own plain words.
    """
    current = _read_bytes(relative)
    if current is None:
        if path.exists():
            raise DraftStorageRefused(FILE_UNREADABLE)
        return
    known = draft_reads.revision_of(thread_id, path) or str(existing["recorded_revision"])
    if document_revision(current) != known:
        raise DraftStorageRefused(_unread_change_refusal(str(existing["path"]), current))


def due_fields() -> dict[str, Any]:
    """An email draft tool's ``due``/``clear_due`` parameters, in the raise tools' shared words."""
    from plans.public import ask_due

    return ask_due.schemas(ask_due.DUE_DRAFT, ask_due.CLEAR_DRAFT)


def _asked_due(context: dict[str, Any]):
    """The asker's ``due``/``clear_due`` from a draft tool's call, checked before anything is written."""
    from plans.public import PlanInputError, ask_due

    try:
        return ask_due.lift({field: context[field] for field in ask_due.FIELDS if field in context})
    except PlanInputError as exc:
        raise DraftStorageRefused(f"Not saved: {exc}") from None


def _place_draft(thread_id: str, draft_id: str, asked) -> str:
    """Store the asker's side for an email draft's ask; the line the tool result ends with."""
    from plans.public import ask_place

    db = get_db()
    try:
        with write_transaction(db, scope="draft_ask_due"):
            owner = db.execute("SELECT user_id, project_id FROM threads WHERE id=?", (thread_id,)).fetchone()
            user_id = str(owner["user_id"]) if owner and owner["user_id"] else ask_place.only_person(db)
            if user_id is None:
                return ""
            source = ask_place.Source(agent_thread_id=thread_id, project_id=(owner["project_id"] or None) if owner else None)
            line = ask_place.asker_due(db, user_id, f"draft:{draft_id}", due=asked.due,
                                       clear_due=asked.clear, asker_id=thread_id, source=source)
    finally:
        db.close()
    ask_place.notify(user_id)
    return line


async def save_draft(
    *, thread_id: str, kind: str, extension: str, prefix: str, account_id: str,
    target: dict[str, Any], text: str, draft_id: object, context: dict[str, Any], description: str,
) -> dict[str, Any]:
    """Write and record a reviewed draft under the canonical thread working root.

    An email draft is an ask in the person's Activity: its result also carries ``placement``, the
    line saying where the ask sits after the asker's ``due`` (``plans.ask_due``).
    """
    asked = _asked_due(context)
    saved = await _save_draft(
        thread_id=thread_id, kind=kind, extension=extension, prefix=prefix, account_id=account_id,
        target=target, text=text, draft_id=draft_id, context=context, description=description,
    )
    if kind == "email":
        saved["placement"] = await run_in_db(_place_draft, thread_id, str(saved["draft_id"]), asked)
    return saved


async def _save_draft(
    *, thread_id: str, kind: str, extension: str, prefix: str, account_id: str,
    target: dict[str, Any], text: str, draft_id: object, context: dict[str, Any], description: str,
) -> dict[str, Any]:
    # A new draft has no id yet, so nothing can be sending it.
    async with draft_lock(str(draft_id)) if draft_id is not None else contextlib.nullcontext():
        existing = await run_in_db(checked_open_draft, thread_id, draft_id, kind, account_id)
        path, relative = await run_in_db(_draft_path, thread_id, existing, prefix, kind, extension)
        if existing is not None:
            # Before anything is written: an agent never saves over a change it never read.
            await run_in_db(_refuse_unread_change, thread_id, existing, path, relative)
        written = await WriteFileTool(workspace=config.WORKSPACE, allowed_dir=_workspace_root()).execute(
            path=str(path), content=text, description=description,
            **{key: value for key, value in context.items() if key.startswith("_")},
        )
        if isinstance(written, str) and written.startswith("Error"):
            raise DraftStorageRefused(written.removeprefix("Error: "))
        if kind == "email":
            from registry.observed_write import register_observed_write
            await run_in_db(register_observed_write, thread_id, {"path": str(path), "description": description},
                            ("path", "description"), written, name="write_file", is_cc_builtin=False, origin=None, db=None)
        data = await run_in_db(_read_bytes, relative)
        if data != text.encode("utf-8"):
            raise DraftStorageRefused(_changed_while_saving(relative, data or b"") if existing else CHANGED_WHILE_SAVING)
        if existing:
            saved = await run_in_db(record_draft, str(existing["id"]), data, target)
            # This save just served the file's bytes; what the agent read of it is no longer apart.
            draft_reads.clear(thread_id, path)
            return saved
        return await run_in_db(create_draft, thread_id, kind, relative, data, target)
