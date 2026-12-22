"""Take in a change written to an open live document's file by a program other than CORSIA.

CORSIA's own writes reach viewers through the document's lane. A shell command, git or another
editor writes the file directly, so while the document is open its file is watched, and each
change runs the lane's existing import. Only a document someone is looking at is watched: people
leave many documents open in tabs and other threads, and those only need to be current once they
are looked at again, so gaining focus checks the file once and the watch runs while it lasts. A
document out of view can't write over a newer file either way: every write imports the file first.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from watchfiles import awatch

if TYPE_CHECKING:
    from doceditor.live_lane import DocumentLane
    from doceditor.live_runtime import LiveEntry

log = logging.getLogger(__name__)

# An editor's save is often several file events (write a temporary file, rename it over); 200 ms
# folds them into one import while the person still sees the change well within a second.
# watchfiles' own default (1.6 s) would be the larger part of that wait.
DEBOUNCE_MS = 200
# How often the watcher thread checks whether it was asked to stop; the cost of closing a document.
STEP_MS = 50


class OutsideWriteWatch:
    """One operating-system change subscription for one open document's folder, filtered to its file.

    The folder is watched, not the file: a save by rename replaces the file, and a watch on the old
    file would see nothing after the first such save.
    """

    def __init__(self, path: Path, lane: DocumentLane) -> None:
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run(path, lane), name=f"live-watch:{path.name}")

    async def _run(self, path: Path, lane: DocumentLane) -> None:
        name = path.name
        try:
            async for _changes in awatch(
                path.parent,
                watch_filter=lambda _change, changed: os.path.basename(changed) == name,
                recursive=False,
                debounce=DEBOUNCE_MS,
                step=STEP_MS,
                stop_event=self._stop,
            ):
                if lane.closed:
                    return
                # CORSIA's own writes land here too; the import compares the file's hash with the
                # document's and does nothing when they match.
                lane.schedule(lane.take_outside_change)
        except Exception as error:  # noqa: BLE001 - a lost watch must never affect the open document
            if not self._stop.is_set():
                log.warning("Stopped watching %s for outside changes: %s", path.name, error)

    @property
    def ended(self) -> bool:
        """The watch stopped on its own (the folder went, or the OS refused it) or was stopped."""
        return self._task.done()

    async def stop(self) -> None:
        self._stop.set()
        await asyncio.gather(self._task, return_exceptions=True)


async def follow_focus(entry: LiveEntry, viewer: object, focused: object) -> None:
    """One viewer's document came into or went out of view; watch its file exactly while someone is looking.

    Coming into view also takes in a change written while nobody was looking. The watch is started or
    detached without yielding, so focus frames arriving together can't leave two watches or none.
    """
    if not isinstance(focused, bool):
        raise ValueError("A focus frame needs focused true or false")
    lane = entry.lane
    gained = focused and viewer not in entry.lookers
    (entry.lookers.add if focused else entry.lookers.discard)(viewer)
    if lane.closed:
        return
    stopping = None
    if entry.lookers and (entry.watch is None or entry.watch.ended):
        # A watch that ended on its own is replaced by the next focus frame from any viewer.
        entry.watch = OutsideWriteWatch(entry.live.path, lane)
    elif not entry.lookers and entry.watch is not None:
        stopping, entry.watch = entry.watch, None
    if gained:
        lane.schedule(lane.take_outside_change)
    if stopping is not None:
        await stopping.stop()
