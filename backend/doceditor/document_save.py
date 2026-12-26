"""Validated document save domain logic shared by HTTP and agent adapters."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from core.skill_validation import is_skill_file
from core.system_projection import is_system_projection_path
from core.workspace_context_sources import is_workspace_context_file
from doceditor.comment_actions import DocumentWriter
from doceditor.document_save_errors import (
    CREATE_FAILED_MESSAGE, WRITE_FAILED_MESSAGE, DocumentSaveError, FileChangedOutside,
)
from doceditor.document_scope import (
    MAX_TEXT_BYTES,
    UI_THREAD,
    ProjectNotFound,
    path_write_allowed,
    revision,
    scope_bases,
)
from infra import config
from infra.auth import owns_thread
from infra.database import get_db
from infra.db_async import run_in_db, run_off_db, run_read
from infra.guidance_git import save_with_history
from infra.guidance_targets import HistoryTarget, guidance_target, history_target
from infra.guidance_messages import saver_author
from infra.internal_principal import current_internal_user
from registry import service as registry_service
from registry.durable_writes import write_text
from registry.promoted_path import moved_save_message
from registry.shared_write_errors import DurableWritePolicyError
from registry.shared_document_events import report_plain_write
from tools.file_write_completion import record_context_source_change

_log = logging.getLogger(__name__)
STALE_MESSAGE = "Couldn’t accept these suggestions because this document changed while they were being accepted. Try again."


@dataclass(frozen=True)
class DocumentSave:
    path: str
    text: str
    description: str | None = None
    project_id: str | None = None
    thread_id: str | None = None
    create: bool = False


def _invalid_skill_save_error(errors: tuple[str, ...], line: str) -> DocumentSaveError:
    """Carry the canonical skill refusal through document-save adapters unchanged."""
    return DocumentSaveError(
        "invalid_skill",
        line,
        {"message": "Invalid SKILL.md", "errors": list(errors), "line": line},
    )


def _refuse_invalid_skill(path: Path, text: str) -> None:
    """Refuse a SKILL.md that would not load, before any byte is written; other files pass."""
    if not is_skill_file(path):
        return
    from infra.skill_save_validation import invalid_skill_write

    if (refusal := invalid_skill_write({path: text.encode()})) is not None:
        raise _invalid_skill_save_error(refusal.errors, refusal.line)


def _saved_payload(resolved: Path, actor_thread_id: str, extra: dict) -> dict:
    """Build the editor's save receipt after bytes and registration landed.

    The context-source notice is the same owner the agent file tools use. On
    failure the save stays successful and the receipt carries the failure text
    so the client can show it; nothing retries.
    """
    notice_error = record_context_source_change(
        resolved, thread_id=actor_thread_id, workspace=config.WORKSPACE
    )
    stat = resolved.stat()
    payload = {
        **extra,
        "saved": True,
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "revision": revision(resolved.read_bytes()),
    }
    if notice_error is not None:
        payload["context_notice_error"] = notice_error
    return payload


async def _save_validated(
    path: Path, text: str, author: Callable[[], str], reason: str | None, write, *,
    expected_sha256: str | None = None, history_required: bool = False, accepted: tuple[str, ...] = (),
) -> dict:
    """Write a validated editor save. Guidance and recorded documents go through history off the DB
    executor, whose workers its lock wait and sweep would otherwise hold (issue #2272)."""
    target = await run_in_db(history_target, path, Path(config.WORKSPACE))
    if target is None:
        if history_required:
            raise DocumentSaveError("history_off", "This file has no recorded history")
        _refuse_invalid_skill(path, text)
        return await run_in_db(write, path, expected_sha256)
    return await run_off_db(_guided_write, path, target, text, author, reason, write, expected_sha256, history_required, accepted)


def _guided_write(
    path: Path, target: HistoryTarget, text: str, author: Callable[[], str], reason: str | None, write,
    expected_sha256: str | None = None, history_required: bool = False, accepted: tuple[str, ...] = (),
) -> dict:
    """Blocking. Run a validated editor save of a guidance file or document through its history (issue #2272).

    ``expected_sha256`` is checked by the history writer and passed to the file writer for its
    publication check, including on the unrecorded fallback. ``history_required`` writes nothing unless the version is recorded. The owner
    report's diff runs after the save, never under the history lock."""
    payloads: list[dict] = []
    reports: list[Callable[[], None]] = []
    saved = save_with_history(
        {path: text.encode()}, workspace=Path(config.WORKSPACE), target=target,
        author=author(), reason=reason, expected=None if expected_sha256 is None else {path: expected_sha256},
        atomic=history_required, write=lambda _path, _data: payloads.append(write(path, expected_sha256, reports)),
        accepted_suggestions=accepted,
    )
    if saved.outcome == "refused":
        assert saved.line is not None
        if saved.reason == "lesson-outside-placement":
            raise DocumentSaveError("lesson-outside-placement", saved.line, {"errors": list(saved.errors), "line": saved.line})
        raise _invalid_skill_save_error(saved.errors, saved.line)
    if saved.outcome == "stale":
        from registry.durable_write_preconditions import check_expected_content

        try:
            check_expected_content(path, expected_sha256)
        except FileChangedOutside:
            pass
        raise DocumentSaveError("stale", STALE_MESSAGE)
    if history_required and saved.outcome not in {"written", "unchanged"}:
        kind = "history_off" if saved.outcome in {"history-off", "ordinary"} else "save_failed"
        raise DocumentSaveError(kind, saved.line or "History could not be recorded")
    if not payloads:
        raise DocumentSaveError("save_failed", saved.line or "Document was not saved")
    # Only a save that stays written reaches its owner; a refused one was put back.
    for report in reports:
        report()
    if saved.line is not None:
        payloads[0][f"{target.kind}_history"] = saved.line
    payloads[0]["version"] = saved.sha
    return payloads[0]


def _validate_document_write(
    body: DocumentSave, user_id: str, *, moved_notice: bool = False, in_process: bool = False,
) -> Path:
    """Blocking. Every rejection comes before any write or Git side effect.

    ``moved_notice``: a person's save to a path a promote left is refused as "moved" with the
    document's new path, not as a missing file.
    ``in_process``: an agent's in-process API call, authenticated as the person.
    """
    db = get_db()
    try:
        if body.thread_id and not owns_thread(body.thread_id, user_id, db=db):
            raise DocumentSaveError("thread_not_found", "Thread not found")
        try:
            bases = scope_bases(body.project_id, db)
        except ProjectNotFound as exc:
            raise DocumentSaveError("project_not_found", str(exc)) from exc
        path = Path(body.path).expanduser()
        try:
            resolved = path.resolve(strict=not body.create)
        except OSError as exc:
            # Only inside this scope's roots, so a probe outside them learns nothing about promotes.
            moved = moved_save_message(path, db=db) if moved_notice and path_write_allowed(path.resolve(strict=False), bases) else None
            from doceditor.document_save_errors import MISSING_DOCUMENT_MESSAGE
            raise DocumentSaveError("moved" if moved else "no_such_file", moved or MISSING_DOCUMENT_MESSAGE) from exc
        # The System projection is generated, so nobody saves it. Workspace context files follow
        # their owner, except on the in-process path, which ownership would read as the person.
        if is_system_projection_path(resolved, config.WORKSPACE) or (
            in_process and is_workspace_context_file(resolved, config.WORKSPACE, db=db)
        ):
            raise DocumentSaveError("context_read_only", "Context file is read-only via the doc API")
        if not path_write_allowed(resolved, bases):
            raise DocumentSaveError("outside_scope", "Path is outside this scope's roots")
    finally:
        db.close()
    if len(body.text.encode()) > MAX_TEXT_BYTES:
        raise DocumentSaveError("too_large", "Document too large")
    if body.create:
        if resolved.exists():
            raise DocumentSaveError("already_exists", "File already exists")
    elif not resolved.is_file():
        raise DocumentSaveError("not_a_file", "Not a file")
    return resolved


def validate_live_write(path: Path, text: str, actor) -> Path:
    """Validate each live operation with its server-issued caller context."""
    if actor is None:
        raise DocumentSaveError("thread_not_found", "Live writes require a current actor")
    user_id = actor.user_id
    thread_id = None if actor.thread_id == UI_THREAD else actor.thread_id
    if user_id is None and thread_id is not None:
        db = get_db()
        try:
            row = db.execute("SELECT user_id FROM threads WHERE id=?", (thread_id,)).fetchone()
            user_id = row[0] if row else None
        finally:
            db.close()
    if user_id is None:
        raise DocumentSaveError("thread_not_found", "Thread not found")
    resolved = _validate_document_write(DocumentSave(
        str(path), text, description=actor.description, project_id=actor.project_id,
        thread_id=thread_id,
    ), user_id, in_process=current_internal_user() is not None)
    # The live lane renames bytes itself, so the SKILL.md check the HTTP save runs in
    # _save_validated must run here, before the rename (a guidance file never goes live).
    _refuse_invalid_skill(resolved, text)
    return resolved


def write_atomic_plain(path: Path, text: str, prior_sha256: str | None = None) -> None:
    """Replace a document's text whole, with no application-DB transaction: a failure leaves the file as it was.

    Validation and registration stay with the document save owner. The stage
    name is deterministic so recovery can remove it after a killed process.
    With ``prior_sha256``, the file is compared with it immediately before the
    rename, in this same synchronous call. A writer can still race the check and rename.
    Without it, a missing file is created with the umask's default permissions.
    """
    from tools.filesystem_effects import stage_bound_bytes, unlink_bound_file

    leaf = f".corsia-live-{path.name}.stage"
    stage = path.with_name(leaf)
    unlink_bound_file(stage, missing_ok=True)
    try:
        from registry.durable_write_preconditions import checked_file_mode, replace_if_expected

        try:
            mode = checked_file_mode(path, prior_sha256)
        except FileNotFoundError:
            if prior_sha256 is not None:
                raise
            mode = None
        stage_bound_bytes(path, text.encode("utf-8"), leaf=leaf, mode=mode)
        replace_if_expected(stage, path, prior_sha256)
    finally:
        unlink_bound_file(stage, missing_ok=True)


def _write_plain(path: Path, text: str, *, create: bool) -> None:
    """Blocking. Write a plain save's bytes. A failed replacement is refused, and the file is as it was.

    Two kinds of file can't be replaced and are written in place, where a failure can cut them short and
    is raised as it is: one with several hard links, and one whose folder permits no new file or rename.
    """
    from tools.filesystem_effects import bound_parent

    fd = -1
    try:
        try:
            with bound_parent(path, create_parents=create) as parent, contextlib.suppress(FileNotFoundError):
                # A rename would replace a read-only file, so ask for write access to the file itself first.
                fd = parent.open_file(os.O_WRONLY)
            in_place = fd >= 0 and os.fstat(fd).st_nlink > 1
            if not in_place:
                write_atomic_plain(path, text)
        except OSError as exc:
            # Only the system's own refusal has an errno; an unsafe path's FilesystemBindingError has none.
            in_place = fd >= 0 and exc.errno in (errno.EACCES, errno.EPERM)
            if not in_place:
                _log.warning("document write failed: %s", exc.strerror or type(exc).__name__)
                message = CREATE_FAILED_MESSAGE if create else WRITE_FAILED_MESSAGE
                raise DocumentSaveError("save_failed", message) from exc
        if in_place:
            with open(fd, "wb", closefd=False) as file:
                file.truncate()
                file.write(text.encode("utf-8"))
    finally:
        if fd >= 0:
            os.close(fd)


def _write_document(
    body: DocumentSave, resolved: Path, direct_user: bool, expected_sha256: str | None = None,
    reports: list[Callable[[], None]] | None = None, suppress_feedback: bool = False,
) -> dict:
    """Blocking. Write a validated document and resolve its artifact identity; with ``reports``, the
    owner report is left there for the caller to run once it holds no lock."""
    if expected_sha256 is not None:
        from registry.durable_write_preconditions import check_expected_content

        try:
            check_expected_content(resolved, expected_sha256)
        except FileChangedOutside as exc:
            raise DocumentSaveError("stale", STALE_MESSAGE) from exc
    try:
        decision = write_text(
            resolved,
            body.text,
            thread_id=body.thread_id or UI_THREAD,
            project_id=body.project_id,
            workspace=config.WORKSPACE,
            description=body.description,
            direct_user=direct_user,
            notify=False,
            expected_sha256=expected_sha256,
            suppress_feedback=suppress_feedback,
        )
    except DurableWritePolicyError as exc:
        raise DocumentSaveError("durable_write_policy", str(exc)) from exc
    actor = body.thread_id or UI_THREAD
    if isinstance(decision, dict):
        return _saved_payload(resolved, actor, {**decision, "_notification": decision["artifact"]})
    reaches_owner = decision is not None and decision.reaches_owner
    before = resolved.read_bytes() if reaches_owner or (not body.thread_id and resolved.is_file()) else None
    from doceditor.comment_snapshots import adopt_before_write
    adopt_before_write(resolved, before=before, artifact_id=decision.artifact_id if decision else None)
    # Only the thread-less save compares against the file's prior bytes; a threaded
    # save compares against its registration's last_written_sha256.
    prior_sha256 = hashlib.sha256(before).hexdigest() if before is not None and not body.thread_id else None
    _write_plain(resolved, body.text, create=body.create)
    new_sha256 = hashlib.sha256(body.text.encode("utf-8")).hexdigest()
    db = get_db()
    try:
        artifact_type = registry_service.classify(resolved)
        if body.thread_id:
            # The thread registers the write; the edit is the user's unless an agent made it.
            artifact = registry_service.register_write_strict(
                body.thread_id, str(resolved), metadata={"last_written_sha256": new_sha256},
                actor_thread_id=UI_THREAD if direct_user else None, db=db,
            )
        else:
            artifact = registry_service.resolve_file_identity(str(resolved), db=db)
            if artifact is not None:
                from registry.review_edit_journal import note_content_edit

                note_content_edit(
                    db, artifact, previous_sha256=prior_sha256,
                    new_sha256=new_sha256, actor_thread_id=UI_THREAD,
                )
        if reports is None:
            _report(decision, resolved, before, actor, db, suppress_feedback=suppress_feedback)
        else:
            reports.append(lambda: _report(decision, resolved, before, actor, suppress_feedback=suppress_feedback))
    finally:
        db.close()
    notification = artifact or {
        "integration": "workspace",
        "type": artifact_type,
        "external_id": str(resolved),
    }
    return _saved_payload(resolved, actor, {"artifact": artifact, "_notification": notification})


def _report(decision, resolved: Path, before: bytes | None, actor: str, db=None, *, suppress_feedback: bool = False) -> None:
    """Report a saved write to its owner; the bytes are saved, so a failure never fails the save."""
    own = db is None
    db = db or get_db()
    try:
        report_plain_write(decision, resolved, before, thread_id=actor, db=db, suppress_feedback=suppress_feedback)
    except Exception as exc:
        _log.warning("owner report failed for saved artifact %s: %s", decision.artifact_id, type(exc).__name__)
    finally:
        if own:
            db.close()


async def save_document_text(
    body: DocumentSave, user_id: str, *, by_agent: bool = False, reason: str | None = None,
    expected_sha256: str | None = None, author: str | None = None, history_required: bool = False,
    accepted: tuple[str, ...] = (), suppress_feedback: bool = False,
) -> dict:
    """Shared validated document writer for editor saves and accepted suggestions (``accepted``: their ids).

    ``by_agent`` saves as ``body.thread_id``, not as the user: guidance history is authored
    by that thread, and the scope-structure rules apply as they do to its file tools.
    """
    in_process = current_internal_user() is not None  # who asked, settled before any job runs
    resolved = await run_in_db(lambda: _validate_document_write(body, user_id, moved_notice=not by_agent, in_process=in_process))
    from doceditor.live_admission import falls_back_to_plain
    from doceditor.live_runtime import get_documents
    from doceditor.live_tools import find_live
    manager = get_documents()
    if manager is None or await run_off_db(guidance_target, resolved, config.WORKSPACE) is not None:
        return await _save_legacy_document(body, resolved, user_id, by_agent, reason, expected_sha256, author, history_required, accepted, suppress_feedback)
    async with manager.admission_lock(resolved):
        if (entry := find_live(resolved)) is not None:
            from doceditor import live_events
            live_events.emit("legacy_save_refused", artifact_id=entry.artifact_id, code="document_live")
            message = "This document is being edited live. Reload to keep editing; your text is still in this tab."
            raise DocumentSaveError("document_live", message, {"code": "document_live", "message": message})
        refused = manager.refused_stores.get(resolved)
        if refused is not None and not falls_back_to_plain(refused["code"]):
            # The file must not move away from acknowledged text the store still holds.
            raise DocumentSaveError(refused["code"], refused["message"], dict(refused))
        return await _save_legacy_document(body, resolved, user_id, by_agent, reason, expected_sha256, author, history_required, accepted, suppress_feedback)


async def _save_legacy_document(
    body: DocumentSave, resolved: Path, user_id: str, by_agent: bool,
    reason: str | None, expected_sha256: str | None, author: str | None = None,
    history_required: bool = False, accepted: tuple[str, ...] = (), suppress_feedback: bool = False,
) -> dict:
    """Keep the validated legacy writer intact under the admission boundary."""
    thread_id = body.thread_id if by_agent else None
    result = await _save_validated(
        resolved,
        body.text,
        lambda: author or (saver_author(thread_id=thread_id) if thread_id else saver_author(user_id=user_id)),
        reason,
        lambda path, expected, reports=None: _write_document(
            body, path, direct_user=not by_agent, expected_sha256=expected, reports=reports,
            suppress_feedback=suppress_feedback,
        ),
        expected_sha256=expected_sha256, history_required=history_required, accepted=accepted,
    )
    notification = result.pop("_notification")
    if notification is not None:
        await run_read(registry_service.notify_changed, notification)
    return result


def agent_document_writer(thread_id: str, user_id: str) -> DocumentWriter:
    """Writer for a suggestion an agent accepts, preserving a person suggestion's author."""
    async def write(
        path: str, text: str, project_id: str | None, reason: str, expected_sha256: str | None,
        suggestion_author: str | None, accepted: tuple[str, ...],
    ) -> dict:
        author = saver_author(user_id=suggestion_author) if suggestion_author else None
        return await save_document_text(
            DocumentSave(path=path, text=text, thread_id=thread_id, project_id=project_id),
            user_id, by_agent=True, reason=reason, expected_sha256=expected_sha256, author=author, accepted=accepted,
        )
    return write
