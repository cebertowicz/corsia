"""Drafts of outbound actions (email, calendar invites, texts): create, re-record, claim, mark sent.

The draft's text is a workspace document the person can open. This module records
the revision (sha256 of the document's bytes) and server time of each save made
through the draft tools; ``tools.action_gate`` refuses a send whose document no
longer hashes to the recorded revision, or whose recorded time the person's
newest message does not follow. Nothing else writes these columns.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid

from doceditor.document_scope import revision as document_revision
from infra.database import write_transaction
from infra.time import utc_now_iso
from infra.write_effects import after_commit

KINDS = ("email", "invite", "message")


class DraftError(ValueError):
    """A draft call the stored state refuses."""


def _notify_after_commit(conn, draft_id: str) -> None:
    try:
        row = conn.execute(
            "SELECT d.id, d.thread_id, d.kind, d.state, t.user_id FROM action_drafts d "
            "JOIN threads t ON t.id=d.thread_id WHERE d.id=?", (draft_id,),
        ).fetchone()
        if row:
            frame = {"type": "artifacts_changed", "draft_id": row["id"], "thread_id": row["thread_id"],
                     "kind": row["kind"], "state": row["state"]}
            user_id = row["user_id"]
            def send():
                from infra import state
                state.broadcast_to_user(user_id, frame)
            after_commit(conn, send)
    except Exception:  # Notification is best-effort; the draft write must still succeed.
        logging.getLogger(__name__).exception("Could not schedule draft change notification")


def create_draft(
    thread_id: str,
    kind: str,
    path: str,
    data: bytes,
    target: dict | None = None,
    *,
    db: sqlite3.Connection | None = None,
) -> dict:
    """Open a draft for ``path`` (workspace-relative) holding ``data``; records its revision."""
    if kind not in KINDS:
        raise DraftError(f"Unknown draft kind: {kind!r}")
    draft_id = uuid.uuid4().hex
    now = utc_now_iso()
    with write_transaction(db, scope="action_draft_create") as conn:
        conn.execute(
            "INSERT INTO action_drafts (id, thread_id, kind, path, target_json,"
            " recorded_revision, recorded_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (draft_id, thread_id, kind, path, json.dumps(target or {}),
             document_revision(data), now, now),
        )
        _notify_after_commit(conn, draft_id)
    return {"draft_id": draft_id, "revision": document_revision(data), "recorded_at": now}


def record_draft(
    draft_id: str, data: bytes, target: dict | None = None, *, db: sqlite3.Connection | None = None,
) -> dict:
    """Record ``data`` as the open draft's current bytes, at server time now.

    ``target`` replaces the stored target when given; None keeps it.
    """
    revision = document_revision(data)
    now = utc_now_iso()
    with write_transaction(db, scope="action_draft_record") as conn:
        if target is None:
            cursor = conn.execute(
                "UPDATE action_drafts SET recorded_revision=?, recorded_at=?"
                " WHERE id=? AND state='open'",
                (revision, now, draft_id),
            )
        else:
            cursor = conn.execute(
                "UPDATE action_drafts SET recorded_revision=?, recorded_at=?, target_json=?"
                " WHERE id=? AND state='open'",
                (revision, now, json.dumps(target), draft_id),
            )
        if cursor.rowcount != 1:
            raise DraftError("There is no open draft with that id.")
        _notify_after_commit(conn, draft_id)
    return {"draft_id": draft_id, "revision": revision, "recorded_at": now}


def _transition(draft_id: str, before: str, after: str, db, *, require_thread_id: str | None = None, **columns) -> None:
    """Move one draft ``before`` -> ``after``; any other current state is refused.

    ``require_thread_id`` adds the conversation to the same conditional UPDATE, so a
    verb only its own conversation may perform settles in one statement.
    """
    sets = ", ".join(["state=?", *(f"{name}=?" for name in columns)])
    where = "WHERE id=? AND state=?" + (" AND thread_id=?" if require_thread_id is not None else "")
    tail = (draft_id, before) if require_thread_id is None else (draft_id, before, require_thread_id)
    with write_transaction(db, scope="action_draft_transition") as conn:
        cursor = conn.execute(
            f"UPDATE action_drafts SET {sets} {where}",
            (after, *columns.values(), *tail),
        )
        if cursor.rowcount != 1:
            raise DraftError(f"The draft is not {before}.")
        if before == "sending":
            conn.execute("DELETE FROM activity_draft_acknowledgements WHERE draft_id=?", (draft_id,))
        if after in ("sent", "discarded"):
            from plans import public

            public.ask_place_settle.draft_settled(conn, draft_id, after, columns.get("discarded_by"))
        _notify_after_commit(conn, draft_id)


def claim_for_send(draft_id: str, *, db: sqlite3.Connection | None = None) -> None:
    """Take an open draft for one send, so a parallel or retried call cannot also send it."""
    _transition(draft_id, "open", "sending", db)


def release_claim(draft_id: str, *, db: sqlite3.Connection | None = None) -> None:
    """Return a claimed draft to open after the send provably did not happen."""
    _transition(draft_id, "sending", "open", db)


def discard_draft(draft_id: str, *, db: sqlite3.Connection | None = None) -> None:
    """Close an open draft as not to send, once: the person's Don't send."""
    _transition(draft_id, "open", "discarded", db, discarded_by="person")


def withdraw_draft(draft_id: str, thread_id: str, *, db: sqlite3.Connection | None = None) -> None:
    """Close an open draft as not to send, once, by the conversation that saved it.

    Recorded as the agent's withdrawal, never as the person's Don't send, so the
    person's Activity records and the agent's notice stay truthful.
    """
    _transition(draft_id, "open", "discarded", db, discarded_by="agent", require_thread_id=thread_id)


def mark_sent(
    draft_id: str, external_id: str | None, *, db: sqlite3.Connection | None = None,
) -> None:
    """Close a claimed draft as sent, once, keeping the provider's id for it."""
    _transition(draft_id, "sending", "sent", db, sent_at=utc_now_iso(), external_id=external_id)
