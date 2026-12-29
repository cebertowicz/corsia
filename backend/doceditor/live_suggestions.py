"""Live suggestion adapter; canonical quote and batch rules stay in comment_actions."""
from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from doceditor.document_scope import UI_THREAD, revision
from doceditor.live_lane import Operation, LaneRefused
from doceditor.live_publication_record import WriteActor
from doceditor.live_tools import find_live
from doceditor.suggestion_history import attach_unfinished, note_landed
from infra.database import get_db
from infra.db_async import run_in_db


def suggestion_text(live, operation: Operation):
    """Resolve immutable input at the lane start, refusing changed tracked quotes."""
    from doceditor.comment_actions import (
        CommentActionError, INSERT_STALE_MESSAGE, STALE_MESSAGE, already_applied)
    from doceditor.comment_batch_actions import batch_edit
    rows = [json.loads(value) for value in operation.suggestions]
    valid, skipped = [], []
    for row in rows:
        if row["id"] in live.ranges:
            # An unfinished accept may have changed the tracked quote itself; its receipt decides.
            if live.range_text(row["id"]) != row["anchor_text"] and not row.get("_unfinished_accept"):
                reason = INSERT_STALE_MESSAGE if row.get("insert_after") else STALE_MESSAGE
                if operation.single_suggestion:
                    raise CommentActionError("stale", reason)
                skipped.append({"id": row["id"], "reason": reason})
                continue
            row["from_off"], row["to_off"] = live.ranges[row["id"]]
        valid.append(row)
    text, accepted, batch_skipped, applied = batch_edit(valid, live.text)
    if operation.single_suggestion and not accepted:
        raise CommentActionError("stale", batch_skipped[0]["reason"])
    return text, tuple(accepted), tuple(skipped + batch_skipped), [row_id for row_id in accepted if row_id not in set(applied)]


async def receipts_now(live, operation: Operation) -> Operation:
    """The same accept with the receipts of its stopped tries judged by the file and read again, inside the lane."""
    rows = [json.loads(value) for value in operation.suggestions]
    if not any(row.get("_unfinished_accept") for row in rows):
        return operation

    def read():
        with closing(get_db()) as db:
            note_landed(db, rows[0]["artifact_id"], lambda: live.on_disk[0])
            attach_unfinished(db, rows)

    await run_in_db(read)
    return replace(operation, suggestions=tuple(json.dumps(row) for row in rows))


async def accept_live(artifact, project_id, rows, actor_thread_id, *, user_id=None, single=False,
                      suggestion_accept=False):
    """Return None only for a legacy file; all adapters share this live branch.

    The lane stores the receipt with the exact texts it writes, just before it writes them.
    """
    from doceditor.accept_writes import AcceptReceipt
    from doceditor.comment_actions import CommentActionError, suggestion_span
    entry = find_live(Path(artifact["path"]))
    if entry is None:
        return None
    live = entry.live
    # Register a range before queueing so browser changes during the wait map it.
    for row in rows:
        if row["id"] not in live.ranges:
            try:
                start, end = suggestion_span(row, live.text)
            except CommentActionError:
                continue
            live.track_range(row["id"], len(live.text[:start].encode("utf-16-le")) // 2,
                             len(live.text[:end].encode("utf-16-le")) // 2)
    actor = WriteActor(actor_thread_id or UI_THREAD, project_id, direct_user=actor_thread_id is None, user_id=user_id,
                       suggestion_accept=suggestion_accept)
    from doceditor.document_save import DocumentSaveError
    from doceditor.document_save_errors import missing_document_refused
    from doceditor.live_store import StoreRefused
    from registry.shared_write_errors import DurableWritePolicyError
    receipt = AcceptReceipt(artifact["id"], rows, several=not single)
    try:
        with missing_document_refused(live.path):
            result = await entry.lane.submit(Operation("accept", actor=actor,
                suggestions=tuple(json.dumps(row) for row in rows), single_suggestion=single, before_accept=receipt.store))
            result.require_landed()
    except Exception as exc:
        await receipt.withdraw_unwritten(artifact["path"])
        if isinstance(exc, (LaneRefused, StoreRefused)):
            raise CommentActionError("save_refused", str(exc)) from exc
        if isinstance(exc, DurableWritePolicyError):
            raise DocumentSaveError("durable_write_policy", str(exc)) from exc
        raise
    return {"accepted": list(result.accepted), "skipped": list(result.skipped), "text": result.text,
            "revision": revision(result.text.encode("utf-8")), "server_saved": result.server_saved, "event_id": receipt.event_id}
