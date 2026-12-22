"""An open document whose file another program removed or renamed: told on its blocking bar until the file is back."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from doceditor.document_save_errors import OUTSIDE_GONE_MESSAGE

if TYPE_CHECKING:
    from doceditor.live_document import LiveDocument

KIND = "file_gone"


class FileGoneNotice:
    """The file-gone notice of one open document.

    Its version and clear watermark are the store's failure record, the one ordering every blocking kind of
    this document uses, so it holds across lanes and restarts with no clock. Whether the file is gone is this
    lane's own observation: a lane opened later re-checks the file when a viewer focuses the document, and its
    first look at a file that is there drops a record an earlier lane left (released while the file was gone).
    CORSIA's own moves close the document first (the move hold), so they never reach this.
    """

    def __init__(self, live: LiveDocument) -> None:
        self.live = live
        self.generation = 0  # the notice's version while the file is missing, else 0
        self.swept = False  # this lane has dropped any record an earlier lane left
        # Held across a store write and the announcement that follows it, and across a viewer's read of both. A
        # read in between would see the new version with no notice, and clear for good a notice still to come.
        self.lock = asyncio.Lock()

    async def gone(self) -> bool:
        """Show the notice; True only when it was not already showing. A refused store write raises."""
        async with self.lock:
            if self.generation:
                return False
            record = await asyncio.to_thread(self.live.store.record_failure, KIND, OUTSIDE_GONE_MESSAGE)
            self.generation, self.swept = record.generation, True
            self.live.failure_changed(KIND, OUTSIDE_GONE_MESSAGE, {"failure_generation": self.generation})
            return True

    async def back(self) -> None:
        """Clear the notice. A refused store write raises with the notice still standing, so the next look retries."""
        async with self.lock:
            if not self.generation and self.swept:
                return
            threshold = await asyncio.to_thread(self.live.store.clear_failure, KIND)
            showing, self.generation, self.swept = self.generation, 0, True
            if showing:
                self.live.failure_changed(KIND, "", {"clears_through": threshold})

    def state(self, threshold: int, *, reconcile: bool) -> tuple[list[dict], list[dict]]:
        """The blocking row and clear a viewer opening now is sent; ``threshold`` is the store's watermark,
        read under the same hold of ``lock`` as this call."""
        if self.generation:
            return [{"kind": KIND, "message": OUTSIDE_GONE_MESSAGE, "failure_generation": self.generation}], []
        return [], [{"kind": KIND, "clears_through": threshold}] if reconcile else []
