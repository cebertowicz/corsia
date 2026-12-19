"""Startup conversion of stored script errors that hold a private key's body.

Before #4212 was fixed, a failed script's stderr was cut to its last 300 characters before
the credential sanitizer saw it. A private key recognized only by its ``BEGIN`` line then
kept its body lines when the cut started inside the key, and that body was stored in the
schedule's ``last_error`` and shown in the owner's notice. Those rows are redacted here.

This runs at startup, not in the schema migration ladder, because only the text itself says
whether a row qualifies. A row converts while its stored error holds a key's ``END`` line and
no matching ``BEGIN`` line before it, so everything before that ``END`` line is key body.
After converting, a row no longer matches: its first ``END`` line then has a ``BEGIN`` line
before it, so the pass is one query once every such row has converted.

What it cannot reach: a body with no ``END`` line, which no rule can recognize, and the
copies of the same text the defect wrote outside ``last_error``, which stay as written:

- the owner's notice, and the context note a repeat on the same day becomes: delivered once,
  and message history is not rewritten;
- a notice parked because its owner was gone (``dead_letter_events``): no product code reads
  a parked payload back;
- a rule-started run's recorded reason (``event_route_decisions.reason``): ``rule explain``
  returns it until the 30-day retention of rule decisions deletes the row.

Remove this pass once every supported install has started a release that contains it (#4247).
"""

from __future__ import annotations

import re

from loguru import logger

from automation import script_schedules as store
from host_access.credential_sanitizer import sanitize_credential_text

_PREFIX = re.compile(r"exited with code -?\d+: ")
_KEY_END = re.compile(r"-----END ((?:[A-Z0-9]+ )*PRIVATE KEY)-----")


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
    if begin in rest[:end.start()]:
        return None
    # The key's own BEGIN line goes back in front, so the sanitizer sees the block it
    # recognizes and redacts the body however the old cut fell.
    return prefix.group() + sanitize_credential_text(f"{begin}\n{rest}")


def convert_stored_key_errors(*, db=None) -> int:
    """Redact each stored script error holding a headless key body; return how many."""
    converted = 0
    for schedule_id, stored in store.errors_holding_key_end(db=db):
        new = redact_headless_key(stored)
        if new is not None and store.replace_last_error(schedule_id, stored, new, db=db):
            converted += 1
            logger.info("stored error key conversion: schedule_id={} redacted", schedule_id)
    return converted
