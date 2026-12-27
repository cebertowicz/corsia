"""The order of comment moves on an open document, so a place captured before a move never replaces it."""
from __future__ import annotations

import threading
import time
from typing import Any

_PLACE = ("snapshot_id", "from_off", "to_off", "anchor_text")


def _place(row: dict[str, Any]) -> tuple:
    return tuple(row.get(field) for field in _PLACE)


class CommentMoves:
    """Which comments were moved, and which of those moves the document's tracked ranges hold.

    A move is stored off the loop and followed on it a moment later, so in between the tracked range is older than
    the stored row. Whoever captures ranges, or reads rows it will track, keeps ``held()`` from that moment;
    ``later`` then says whether a comment was moved after it.

    The document's publisher owns this, so it lasts as long as a save is owed, across a close and reopen.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last = 0
        self._tried: dict[str, tuple[int, tuple]] = {}
        self._landed: dict[str, int] = {}
        self._held: dict[str, int] = {}

    def trying(self, row: dict[str, Any]) -> int:
        """Number a move inside its write transaction, so numbers follow the order moves commit in.

        The clock keeps them above the numbers a save recorded before a restart. The move counts once it
        commits; until then, and after a rollback, only a stored row that shows this place makes it count.
        """
        with self._lock:
            self._last = max(self._last + 1, time.time_ns())
            self._tried[row["id"]] = (self._last, _place(row))
            return self._last

    def landed(self, identifier: str, number: int) -> None:
        """The move committed."""
        with self._lock:
            self._landed[identifier] = max(number, self._landed.get(identifier, 0))

    def follow(self, identifier: str, number: int) -> None:
        """The tracked range now shows this move."""
        with self._lock:
            self._held[identifier] = max(number, self._held.get(identifier, 0))

    def held(self) -> dict[str, int]:
        """The last move each tracked range shows."""
        with self._lock:
            return dict(self._held)

    def later(self, held: dict[str, int] | None, identifier: str, row: dict[str, Any] | None = None) -> bool:
        """Whether the comment was moved after ``held`` was taken.

        A move is told of a moment after its commit. ``row``, the comment as stored now, closes that moment: when
        it shows the place of a move not told of yet, that move committed.
        """
        with self._lock:
            number, place = self._tried.get(identifier, (0, ()))
            if row is not None and number > self._landed.get(identifier, 0) and place == _place(row):
                self._landed[identifier] = number
            return self._landed.get(identifier, 0) > (held or {}).get(identifier, 0)
