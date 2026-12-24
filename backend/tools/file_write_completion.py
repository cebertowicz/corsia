"""Complete a confirmed file save with its optional context-source notice.

One owner records the passive context notice for every supported save surface:
the agent file tools wrap a string result here, and the document-editor API
attaches the same failure text to its JSON receipt.

A completed save also gives an agent's own instruction file its owner
(:func:`own_owner`), so the step that loads it is handed the file the agent just
wrote instead of waiting for the next start-up pass.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from infra.guidance_git import digest, save_with_history
from infra.guidance_messages import saver_author
from tools.file_write_receipt import BANNER_DROPPED_NOTE, write_success_path


_NOTICE_FAILURE = (
    "File saved. The context-change notice could not be recorded; other agents "
    "may still use earlier instructions."
)
_log = logging.getLogger(__name__)
#: The outcomes of a governed receipt that say its write has not landed.
_UNSETTLED = ("pending", "not_started")
_GUIDANCE_ONLY = "For skills, bootloaders and context files only: "
GUIDANCE_PARAMETERS = {
    "reason": {"type": "string", "description": _GUIDANCE_ONLY + "one line on why, naming the decision that changes (not the incident)."},
    "evidence": {"type": "string", "description": _GUIDANCE_ONLY + "identifiers or URLs that back the reason (thread, message, artifact, issue)."},
}


def record_context_source_change(
    path: Path,
    *,
    thread_id: str | None,
    workspace: Path,
) -> str | None:
    """Journal a saved context source; return the visible failure text or None.

    A non-source path deliberately journals nothing and returns None. A
    classifier or journal failure returns the partial-result text: the bytes are
    already saved, but other agents might not receive the passive notice. The
    caller keeps its primary save outcome either way; nothing here retries.
    """
    if not thread_id:
        return None
    try:
        from core.context_source_paths import append_context_source_change

        append_context_source_change(
            None,
            path=str(path),
            workspace=workspace,
            actor_thread_id=thread_id,
        )
    except Exception:
        _log.warning(
            "context-source notice failed for saved file %s",
            path,
            exc_info=True,
        )
        return _NOTICE_FAILURE
    return None


def complete_file_write(
    path: Path,
    result: str,
    *,
    thread_id: str | None,
    workspace: Path,
) -> str:
    """Attach the notice outcome to an agent file tool's string result."""
    failure = record_context_source_change(
        path, thread_id=thread_id, workspace=workspace
    )
    if not settling(result):
        own_owner(path, thread_id=thread_id, workspace=workspace)
    if failure is None:
        return result
    return _with_line(result, "context_notice_error", _NOTICE_FAILURE)


def _receipt(result: str) -> dict | None:
    """The result as a JSON object, or None when it is not one."""
    try:
        parsed = json.loads(result)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def landed(result: str) -> bool:
    """Whether a tool's reply says its save landed: a committed governed write, or a native success receipt.

    A refused write is not. Every outcome a file tool attaches to a landed save reads the reply
    here, so the rule is stated once.
    """
    receipt = _receipt(result)
    if receipt is not None:
        return receipt.get("registry_managed") is True and receipt.get("outcome") not in _UNSETTLED
    return write_success_path(result) is not None


def settling(result: str) -> bool:
    """Whether a governed receipt says its write is still settling or never started.

    Any other result has landed by the time a file tool completes its save, whatever shape its
    receipt has: the write, edit and multi-edit tools each report their own. A refusal never reaches
    a completed save, because a tool answers one before it writes.
    """
    receipt = _receipt(result)
    return receipt is not None and receipt.get("registry_managed") is True and receipt.get("outcome") in _UNSETTLED


def own_owner(path: Path, *, thread_id: str | None, workspace: Path) -> None:
    """Give the agent's own instruction file its owner, at the save that landed on it.

    Such a file reaches an agent's step only with a recorded owner, which the start-up pass
    (``registry.instruction_owners.assign_missing_owners``) supplies at the next start. This is that
    same call made sooner, and only for a file the saving thread owns by where it sits. A failure
    leaves the save as it was: the next start still supplies the owner.
    """
    if not thread_id:
        return
    from infra.database import get_db
    from registry.instruction_owners import classify, ensure_owner

    db = get_db()
    try:
        file = classify(path, workspace=workspace, db=db)
        if file is None or file.scope != "agent" or file.scope_id != thread_id:
            return
        # A file that already has an owner is left alone. ensure_owner reads workflow files from
        # disk and opens its own write transaction, so no caller holds one here.
        ensure_owner(path, workspace=workspace, db=db)
    except Exception:
        _log.warning("own instruction file owner failed for saved file %s", path, exc_info=True)
    finally:
        db.close()


def _with_line(result: str, key: str, line: str) -> str:
    """Keep managed receipts parseable while attaching a visible outcome line."""
    try:
        receipt = json.loads(result)
    except (TypeError, ValueError):
        receipt = None
    if isinstance(receipt, dict) and receipt.get("registry_managed") is True:
        receipt[key] = line
        return json.dumps(receipt, sort_keys=True)
    return f"{result}\n\n{line}"


def note_dropped_banner(result: str) -> str:
    """Say line 1 was left out, on the receipt of a write that landed; any other result is returned as is."""
    return _with_line(result, "note", BANNER_DROPPED_NOTE) if landed(result) else result


def managed_write(
    path: Path, text: str, kwargs: dict, *, reviewed: bool, producer: str, success: str,
    description: str | None = None, owner: str | None = None,
    update_trigger: str | None = None, handle=None, notify: bool = True,
) -> str:
    """The agent file tools' one write: through the registry when a thread owns it, else in
    place through ``handle`` or a bound descriptor; then the context notice. Returns the result.

    ``notify=False`` defers the registry's socket nudge to the caller, which must
    fire it on the event loop with :func:`announce_published_write`; a caller that
    runs this off the loop (where the broadcast layer cannot schedule) needs it."""
    from infra.config import WORKSPACE
    from registry.durable_writes import write_text
    from registry.registration_origin import origin_from_tool_context
    from tools.filesystem_effects import write_bound_bytes

    thread_id = kwargs.get("_thread_id")
    decision = write_text(
        path, text, thread_id=thread_id, project_id=kwargs.get("_thread_project_id"), workspace=WORKSPACE,
        description=description, owner=owner, update_trigger=update_trigger,
        reviewed=reviewed, origin=origin_from_tool_context(thread_id, kwargs, producer),
        notify=notify,
    ) if thread_id else None
    reported = None
    if isinstance(decision, dict):
        success = json.dumps(decision, sort_keys=True)
    else:
        # An ordinary path: the registry decided ownership before this write and the owner hears of it after.
        before = path.read_bytes() if decision is not None and decision.reaches_owner else None
        from doceditor.comment_snapshots import adopt_before_write
        adopt_before_write(path, before=before, artifact_id=decision.artifact_id if decision else None)
        if handle is not None:
            handle.seek(0)
            handle.write(text)
            handle.truncate()
            handle.flush()
        else:
            write_bound_bytes(path, text.encode("utf-8"))
        reported = (decision, before)
    result = complete_file_write(path, success, thread_id=thread_id, workspace=WORKSPACE) if thread_id else success
    if reported is not None:
        _report_plain_write(reported[0], path, reported[1], thread_id)
    return result


def _report_plain_write(decision, path: Path, before: bytes | None, thread_id: str | None) -> None:
    """Report a landed ordinary write to the document's owner under the decision made before it."""
    if decision is None or not decision.reaches_owner or not thread_id:
        return
    from infra.database import get_db
    from registry.shared_document_events import report_plain_write

    db = get_db()
    try:
        # The bytes are saved and the notice recorded: a report failure never fails the write.
        report_plain_write(decision, path, before, thread_id=thread_id, db=db)
    except Exception as exc:
        _log.warning("owner report failed for saved artifact %s: %s", decision.artifact_id, type(exc).__name__)
    finally:
        db.close()


def announce_published_write(result: str) -> str:
    """Fire the deferred artifact nudge for a governed write from the caller's loop.

    The registry broadcast layer schedules onto the running event loop, so a write
    that ran off it (``notify=False``) cannot nudge an open tab itself. This
    caller-side seam fires that one nudge on the loop, after the committed write,
    exactly as the registry did before the write moved off the loop. A failed or
    ungoverned result carries no artifact and nudges nothing.
    """
    from registry import service

    try:
        receipt = json.loads(result)
    except (TypeError, ValueError):
        return result
    if isinstance(receipt, dict) and receipt.get("registry_managed") is True:
        artifact = receipt.get("artifact")
        if artifact:
            service.notify_changed(artifact)
    return result


def save_guided_write(
    path: Path,
    text: str,
    target,
    kwargs: dict,
    expected: bytes | None = None,
    **write_args,
) -> str:
    """Blocking. Save an agent tool's guidance write through the history primitive.

    ``expected`` is the file's bytes as the caller read them before its text read (``read_regular``);
    never the text, which loses CRLF and lone CR and so would refuse an unchanged file."""
    from infra.config import WORKSPACE

    results: list[str] = []
    saved = save_with_history(
        {path: text.encode()}, workspace=WORKSPACE, target=target,
        author=saver_author(thread_id=kwargs.get("_thread_id")), reason=kwargs.get("reason"),
        evidence=kwargs.get("evidence"), expected=None if expected is None else {path: digest(expected)},
        write=lambda target_path, data: results.append(
            managed_write(target_path, data.decode(), kwargs, **write_args)
        ),
    )
    receipt = results[0] if results else None
    result = (
        _with_line(receipt, f"{target.kind}_history", saved.line)
        if receipt is not None and saved.line
        else receipt or saved.line or ""
    )
    return result


async def save_guided_write_and_announce(path: Path, text: str, target, kwargs: dict, **write_args) -> str:
    """Save guidance off-loop, then nudge its managed artifact from the caller loop."""
    from infra.db_async import run_off_db

    result = await run_off_db(
        save_guided_write, path, text, target, kwargs,
        notify=False, **write_args,
    )
    announce_published_write(result)
    return result
