"""Prepare document filesystem facts off the DB worker before atomic admission."""
from __future__ import annotations

import asyncio
import json

from core.message_history import NON_HUMAN_MARKERS
from core.viewing_context import VIEWING_DOCUMENT_KEY, VIEWING_DOCUMENT_TARGET_KEY
from infra import product_events
from infra.database import TransactionOwnershipError, get_db
from infra.db_async import run_in_db
from infra.document_viewing import (
    PreparedViewingDocument, ViewingDocumentSource, materialize_viewing_document,
    resolve_viewing_source, viewing_document_target, viewing_shown_line,
)
from infra.thread_driver import admit_input, admit_within
from infra.turn_claim import run_claiming


def _viewing_target(role, metadata):
    """Pure check: only a human send that names a document has a target."""
    if role != "user" or any((metadata or {}).get(key) for key in NON_HUMAN_MARKERS):
        return None
    return viewing_document_target((metadata or {}).get(VIEWING_DOCUMENT_KEY))


def prepare_viewing_document(thread_id, role, message_id, metadata, db=None):
    """Return a frozen retry note or authorized path; perform only DB work here."""
    target = _viewing_target(role, metadata)
    if target is None:
        return None
    connection = db if db is not None else get_db()
    try:
        if connection.in_transaction:
            raise TransactionOwnershipError("Prepare viewing context before opening a write transaction")
        stored = connection.execute("SELECT metadata FROM messages WHERE id=?", (message_id,)).fetchone()
        prior = json.loads(stored["metadata"] or "{}") if stored else {}
        # Retries need no disk read, including after deletion. Admission still
        # checks the prior target again atomically with the duplicate decision.
        if prior.get(VIEWING_DOCUMENT_TARGET_KEY) == target:
            return PreparedViewingDocument(target, prior.get(VIEWING_DOCUMENT_KEY))
        shown_line = viewing_shown_line((metadata or {}).get(VIEWING_DOCUMENT_KEY))
        source = resolve_viewing_source(connection, thread_id, target, shown_line)
        if source is None:
            return PreparedViewingDocument(target, None, "inaccessible")
        return source
    finally:
        if db is None:
            connection.close()


def _report(thread_id: str | None, outcome: str) -> None:
    """Emit the one ``document.viewing_note`` event: a bounded outcome, no path.

    Called once the send is admitted, for a note resolved fresh for it: never
    for a retry or duplicate that keeps its stored note, never for a send
    admission refused. The send does not wait for the write; shutdown does.
    """
    product_events.emit_product_event(
        "document", "viewing_note", thread_id=thread_id,
        properties={"outcome": outcome, "contract_version": 1},
    )


async def admit_prepared_input(thread_id, *, role, message_id, metadata=None, db=None, within=None, **kwargs):
    """One entry point: DB access check, off-pool file work, then atomic admission, ``within`` the sender's write."""
    # Most sends name no document, so they skip both the extra pool queue and
    # the thread hop; only a fresh source needs the disk.
    source = (
        await run_in_db(prepare_viewing_document, thread_id, role, message_id, metadata, db)
        if _viewing_target(role, metadata) is not None
        else None
    )
    viewing_document = (
        await asyncio.to_thread(materialize_viewing_document, source)
        if isinstance(source, ViewingDocumentSource)
        else source
    )
    write, inside = (admit_input, ()) if within is None else (admit_within, (within,))
    admission = await run_claiming(
        write, *inside, thread_id, role=role, message_id=message_id, metadata=metadata,
        viewing_document=viewing_document, db=db, **kwargs,
        claim_of=lambda committed: committed.batch,
    )
    outcome = viewing_document.outcome if viewing_document is not None else None
    if outcome is not None and not admission.accepted.duplicate:
        _report(thread_id, outcome)
    return admission
