"""The one stored-messages statement the audit reads share."""

from __future__ import annotations

#: Messages still stored past a boundary -- a checkpoint's ``through_seq``, or 0
#: when no cut exists. ``stored_message_pressure`` runs this statement and binds
#: only the thread and the boundary: its measure is of what is stored now, and a
#: ``created_at`` upper bound there would be the current time, which excludes
#: nothing real while costing a ``julianday`` on every message past the boundary
#: (PR #4038 round-1 finding).
STORED_MESSAGES_SQL = (
    "SELECT count(*) AS stored_messages, "
    "coalesce(sum(length(content)),0) AS chars, "
    "coalesce(sum(length(CAST(content AS BLOB))),0) AS bytes "
    "FROM messages WHERE thread_id=? AND seq>?"
)

#: The same statement bounded by a ``created_at`` upper bound; the caller binds
#: the bound as its third parameter. ``restart_holds`` binds the checkpoint's
#: ``installed_at``, so its kept_messages counts only the tail the restart
#: actually carried and never the spans later checkpoints cut. A row whose
#: ``created_at`` cannot be parsed is never excluded by the bound: it was
#: counted before the bound existed, and "created after the boundary" cannot be
#: shown of it.
STORED_MESSAGES_UNTIL_SQL = (
    STORED_MESSAGES_SQL
    + " AND (julianday(created_at) IS NULL OR julianday(created_at)<=julianday(?))"
)
