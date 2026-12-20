"""An open document whose file another program removed or renamed: told on its blocking bar until the file is back."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from doceditor.document_save_errors import OUTSIDE_GONE_MESSAGE

if TYPE_CHECKING:
    from doceditor.live_document import LiveDocument

KIND = "file_gone"


class FileGoneNotice:
    """The file-gone notice of one open document, versioned as the browser's failure ledger needs.

    A version is wall-clock microseconds. A new lane starts its clear point at the time it opens, so a viewer
    who kept an earlier lane's notice (same store, connection dropped while the file was gone) has it cleared
    on reopen, and a later notice from this lane is always newer than that point.
    CORSIA's own moves close the document first (the move hold), so they never reach this.
    """

    def __init__(self, live: LiveDocument) -> None:
        self.live = live
        self.generation = 0  # the notice's version while the file is missing, else 0
        self.last = time.time_ns() // 1000  # the latest version shown or this lane's open time; a clear names it

    def gone(self) -> bool:
        """Show the notice; True only when it was not already showing."""
        if self.generation:
            return False
        self.generation = self.last = max(self.last + 1, time.time_ns() // 1000)
        self.live.failure_changed(KIND, OUTSIDE_GONE_MESSAGE, {"failure_generation": self.generation})
        return True

    def back(self) -> None:
        if not self.generation:
            return
        self.generation = 0
        self.live.failure_changed(KIND, "", {"clears_through": self.last})

    def state(self, *, reconcile: bool) -> tuple[list[dict], list[dict]]:
        """The blocking row and clear a viewer opening now is sent."""
        if self.generation:
            return [{"kind": KIND, "message": OUTSIDE_GONE_MESSAGE, "failure_generation": self.generation}], []
        return [], [{"kind": KIND, "clears_through": self.last}] if reconcile else []
