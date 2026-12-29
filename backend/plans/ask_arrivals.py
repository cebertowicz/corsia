"""Where a lead's read of the asks that arrived since its last one stands.

The runner's Activity sweep names new asks to a list's lead in a passive note, and the note's
details hold every key, so none is lost to the note's short text. ``attention_rank`` reads those
asks a page at a time; the state is on the scope's ``activity_rank_nudges`` row and this module is
the one writer of its arrivals columns. A read covers the notes there were when it began: one that
lands meanwhile joins the next read.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

#: The ``kind`` in the details of the sweep's note on new asks.
NOTE_KIND = "activity_rank"


@dataclass(frozen=True)
class Arrivals:
    """One scope's stored arrivals read; every field None before the first."""

    arrivals_upto: int | None = None  # the newest note a finished read covered
    arrivals_pages: str | None = None  # the read under way, and the asks earlier ones couldn't show

    def under_way(self, lead_id: str) -> dict[str, Any] | None:
        """This lead's own unfinished read; a list's new lead starts its own from the first page."""
        state = json.loads(self.arrivals_pages) if self.arrivals_pages else None
        return state if state and state["marks"] is not None and state["lead"] == lead_id else None

    @property
    def owed(self) -> list[str]:
        """Keys a finished read passed over because their words couldn't be opened; each read tries them again."""
        return json.loads(self.arrivals_pages).get("owed", []) if self.arrivals_pages else []


def stored(db, user_id: str, scope: str) -> Arrivals:
    """The scope's arrivals read as stored now."""
    row = db.execute(
        "SELECT arrivals_upto, arrivals_pages FROM activity_rank_nudges WHERE user_id=? AND scope=?",
        (user_id, scope),
    ).fetchone()
    return Arrivals(*row) if row else Arrivals()


def late(state: dict[str, Any] | None) -> dict[str, int]:
    """The keys a page of this read couldn't show, each with the last such page's number."""
    return (state or {}).get("late", {})


def note_details(scope: str, keys: list[str]) -> dict[str, Any]:
    """What a note on new asks keeps for the read: its list, and every key whole."""
    return {"kind": NOTE_KIND, "scope": scope, "new_keys": keys}


def noted(db, lead_id: str, scope: str, *, after: int, through: int | None) -> tuple[int, list[str]]:
    """The newest note after ``after`` (up to ``through``), and every key those notes name, oldest first."""
    rows = db.execute(
        "SELECT seq, json_extract(details_json,'$.new_keys') AS keys FROM context_change_journal"
        " WHERE object_kind='thread_context' AND object_id=? AND seq>? AND seq<=COALESCE(?,seq)"
        " AND json_extract(details_json,'$.kind')=? AND json_extract(details_json,'$.scope')=? ORDER BY seq",
        (lead_id, after, through, NOTE_KIND, scope),
    ).fetchall()
    keys = dict.fromkeys(key for row in rows for key in json.loads(row["keys"]))
    return (rows[-1]["seq"] if rows else after), list(keys)


def turn_page(tx, user_id: str, scope: str, *, read: Arrivals, lead_id: str, upto: int,
              marks: list[list[Any]] | None, unread: list[str]) -> bool:
    """Record the pages served; None for ``marks`` when that was the last one, which ends the read.

    ``unread`` is what couldn't be shown when this page was read. One that opens later in the same read
    is shown after everything else (``late``), since its own place may be behind the pages served; one
    that still can't be shown on the last page is owed to the next read.
    False, with nothing written, when the read moved since the caller looked at it.
    """
    if stored(tx, user_id, scope) != read:
        return False
    ended = marks is None
    owed = unread if ended else read.owed
    state = {"lead": lead_id, "upto": upto, "marks": marks, "owed": owed}
    if marks is not None:
        # By the page it was last missing from: always past the mark that page left.
        state["late"] = {**late(read.under_way(lead_id)), **dict.fromkeys(unread, len(marks))}
    tx.execute(
        "UPDATE activity_rank_nudges SET arrivals_upto=?, arrivals_pages=? WHERE user_id=? AND scope=?",
        (upto if ended else read.arrivals_upto,
         json.dumps(state) if owed or not ended else None, user_id, scope),
    )
    return True
