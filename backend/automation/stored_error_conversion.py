"""Startup conversion of the script errors stored before #4212 was fixed.

Before #4212 was fixed, a failed script's stderr was cut to its last 300 characters before
the credential sanitizer saw it. The sanitizer recognizes a credential from its first
characters or from the text in front of it, so whichever credential the cut split, the part
after the cut was stored as printed, in the schedule's ``last_error`` and the owner's notice.
Only a private key leaves something such a row can be recognized by, its ``END`` line.

Two passes run at every start, until this module is removed:

- The stored error of every cancelled script schedule is cleared. A cancelled schedule never
  runs again, so nothing would replace that text, and ``automation_list`` returns it to the
  owning agent on every call. This reaches what no rule can recognize, on those rows. It
  also clears the error of a schedule cancelled after the fix; nobody acts on that text.
- A stored error that holds key body in front of a key's ``END`` line is redacted: no
  matching ``BEGIN`` line stands before that line, and what does stand there is more than
  the end of a block the sanitizer had already redacted. (The fixed code cuts after
  sanitizing, so its own rows can start inside such a block.) After converting, a row no
  longer qualifies: its first ``END`` line then has a ``BEGIN`` line before it.

They run at startup, not in the schema migration ladder, because only the text itself says
whether a row holds key body. Once nothing is left to change, a start costs two reads and
no write.

What stays as written, on a schedule that is not cancelled:

- a key body with no ``END`` line, which no rule can recognize;
- the rest of any other credential the cut split (a header's or an assignment's value, a
  URL's password, a cookie, a token): a fragment at the start of the stored text that
  nothing tells from other output.

Either stays until the schedule's next settled run replaces ``last_error``; a script with no
cadence runs only when an event rule starts it, so it can wait longer. A paused schedule
holds no such text: it was registered paused and has not run, or its runs were stopped and
the reason was written over the error.

And the copies of the same text the defect wrote outside ``last_error``:

- the owner's notice, and the context note a repeat on the same day becomes: delivered once,
  and message history is not rewritten;
- a notice parked because its owner was gone (``dead_letter_events``): no product code reads
  a parked payload back;
- a rule-started run's recorded reason (``event_route_decisions.reason``): ``rule explain``
  returns it until the 30-day retention of rule decisions deletes the row.

Remove this module once every supported install has started a release that contains it (#4247).
"""

from __future__ import annotations

import re

from loguru import logger

from automation.script_schedules import MAX_ERROR_CHARS
from host_access.credential_sanitizer import sanitize_credential_text
from infra.database import get_db, write_transaction

_PREFIX = re.compile(r"exited with code -?\d+: ")
_KEY_END = re.compile(r"-----END ((?:[A-Z0-9]+ )*PRIVATE KEY)-----")
_HOLDING_KEY_END = (
    "SELECT id, last_error FROM automation_schedules "
    "WHERE kind='script' AND last_error LIKE 'exited with code %-----END %PRIVATE KEY-----%'"
)


def _redacted_head(begin: str, end: str) -> str:
    """What the sanitizer writes in front of a whole key's ``END`` line."""
    return sanitize_credential_text(f"{begin}\nx\n{end}").removesuffix(end)


def redact_headless_key(error: str) -> str | None:
    """``error`` with its headless key body redacted, or None when there is nothing to do."""
    prefix = _PREFIX.match(error)
    if prefix is None:
        return None
    rest = error[prefix.end():]
    end = _KEY_END.search(rest)
    if end is None:
        return None
    begin = f"-----BEGIN {end.group(1)}-----"
    before = rest[:end.start()]
    # No body stands before the END line when its own BEGIN line does, or when the text there
    # is only the end of an already redacted block (or blank): a tail cut after sanitizing.
    if begin in before or _redacted_head(begin, end.group()).endswith(before.lstrip()):
        return None
    # The key's own BEGIN line goes back in front, so the sanitizer sees the block it
    # recognizes and redacts the body however the old cut fell.
    return prefix.group() + sanitize_credential_text(f"{begin}\n{rest}")


_CANCELLED_WITH_ERROR = "kind='script' AND state='cancelled' AND last_error IS NOT NULL"
_ANY_CANCELLED_WITH_ERROR = "SELECT 1 FROM automation_schedules WHERE " + _CANCELLED_WITH_ERROR + " LIMIT 1"
_CLEAR_CANCELLED = "UPDATE automation_schedules SET last_error=NULL WHERE " + _CANCELLED_WITH_ERROR


def _read(sql: str, db) -> list:
    connection = db or get_db()
    try:
        return connection.execute(sql).fetchall()
    finally:
        if db is None:
            connection.close()


def clear_cancelled_errors(*, db=None) -> int:
    """Clear the stored error of every cancelled script schedule; return how many."""
    if not _read(_ANY_CANCELLED_WITH_ERROR, db):
        return 0
    with write_transaction(db, scope="clear_cancelled_script_errors") as connection:
        return connection.execute(_CLEAR_CANCELLED).rowcount


def _replace_error(schedule_id: str, stored: str, new: str, *, db=None) -> bool:
    """Store ``new`` as the row's error if it still holds ``stored``: a settled run wins."""
    with write_transaction(db, scope="replace_stored_script_error") as connection:
        cursor = connection.execute(
            "UPDATE automation_schedules SET last_error=? WHERE id=? AND kind='script' AND last_error=?",
            (new[:MAX_ERROR_CHARS], schedule_id, stored),
        )
        return cursor.rowcount == 1


def redact_stored_key_errors(*, db=None) -> int:
    """Redact each stored script error holding a headless key body; return how many."""
    converted = 0
    for row in _read(_HOLDING_KEY_END, db):
        new = redact_headless_key(row[1])
        if new is not None and _replace_error(row[0], row[1], new, db=db):
            converted += 1
            logger.info("stored error conversion: schedule_id={} redacted", row[0])
    return converted


def convert_stored_errors(*, db=None) -> tuple[int, int]:
    """Run both passes; return how many errors were cleared and how many redacted."""
    cleared = clear_cancelled_errors(db=db)
    if cleared:
        # The count only: the text is what this pass exists to stop handing on.
        logger.info("stored error conversion: cleared {} cancelled script schedules", cleared)
    return cleared, redact_stored_key_errors(db=db)
