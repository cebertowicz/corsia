"""The one stored-messages statement the audit reads share."""

from __future__ import annotations

#: Messages still stored past a boundary -- a checkpoint's ``through_seq``, or 0
#: when no cut exists. The caller binds the ``created_at`` upper bound:
#: ``stored_message_pressure`` passes the current UTC time (its measure is of
#: what is stored now); ``restart_holds`` passes the checkpoint's
#: ``installed_at``, so its kept_messages counts only the tail the restart
#: actually carried and never the spans later checkpoints cut. A row whose
#: ``created_at`` cannot be parsed is never excluded by the bound: it was
#: counted before the bound existed, and "created after the boundary" cannot
#: be shown of it.
STORED_MESSAGES_SQL = (
    "SELECT count(*) AS stored_messages, "
    "coalesce(sum(length(content)),0) AS chars, "
    "coalesce(sum(length(CAST(content AS BLOB))),0) AS bytes "
    "FROM messages WHERE thread_id=? AND seq>? "
    "AND (julianday(created_at) IS NULL OR julianday(created_at)<=julianday(?))"
)