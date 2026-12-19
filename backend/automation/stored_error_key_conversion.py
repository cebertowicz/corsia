"""Startup conversion of stored script errors that hold a private key's body.

Before #4212 was fixed, a failed script's stderr was cut to its last 300 characters before
the credential sanitizer saw it. The sanitizer recognizes a credential from its first
characters or from the text in front of it, so whichever credential the cut split, the part
after the cut was stored as printed, in the schedule's ``last_error`` and the owner's notice.
Only a private key leaves something such a row can be recognized by, its ``END`` line. Those
rows are redacted here.

This runs at startup, not in the schema migration ladder, because only the text itself says
whether a row qualifies. A row converts while its stored error holds key body in front of a
key's ``END`` line: no matching ``BEGIN`` line stands before that line, and what does stand
there is more than the end of a block the sanitizer had already redacted. (The fixed code
cuts after sanitizing, so its own rows can start inside such a block.) After converting, a
row no longer qualifies: its first ``END`` line then has a ``BEGIN`` line before it. Once
every such row has converted, the pass is one query and no write.

What it cannot reach:

- a key body with no ``END`` line, which no rule can recognize;
- the rest of any other credential the cut split (a header's or an assignment's value, a
  URL's password, a cookie, a token): a fragment at the start of the stored text that
  nothing tells from other output. It stays until the schedule's next settled run replaces
  ``last_error``.

Nor the copies of the same text the defect wrote outside ``last_error``, which stay as written:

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


def convert_stored_key_errors(*, db=None) -> int:
    """Redact each stored script error holding a headless key body; return how many."""
    converted = 0
    for schedule_id, stored in store.errors_holding_key_end(db=db):
        new = redact_headless_key(stored)
        if new is not None and store.replace_last_error(schedule_id, stored, new, db=db):
            converted += 1
            logger.info("stored error key conversion: schedule_id={} redacted", schedule_id)
    return converted
