"""Stored-messages statements for the audit reads."""

from __future__ import annotations

#: Messages still stored past a boundary -- a checkpoint's ``through_seq``, or 0
#: when no cut exists. ``stored_message_pressure`` runs this statement and binds
#: only the thread and the boundary: its measure is of what is stored now, so
#: it carries no ``created_at`` bound -- a bound of the current time excludes
#: nothing real and would cost a ``julianday`` on every message past the
#: boundary.
STORED_MESSAGES_SQL = (
    "SELECT count(*) AS stored_messages, "
    "coalesce(sum(length(content)),0) AS chars, "
    "coalesce(sum(length(CAST(content AS BLOB))),0) AS bytes "
    "FROM messages WHERE thread_id=? AND seq>?"
)

#: Seq is insertion order. The carried tail runs from the boundary up to the
#: first row created after install. An unparseable timestamp before that row
#: stays in the tail because it cannot be shown to be after install.
STORED_MESSAGES_UNTIL_SQL = (
    "SELECT seq, length(content) AS chars, length(CAST(content AS BLOB)) AS bytes, "
    "julianday(created_at)>julianday(?) AS past "
    "FROM messages WHERE thread_id=? AND seq>? ORDER BY seq"
)
