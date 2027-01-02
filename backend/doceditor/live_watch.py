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
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from doceditor.live_lane import DocumentLane
    from doceditor.live_runtime import LiveEntry

log = logging.getLogger(__name__)

# How often a file on screen is looked at. The person sees an outside change well within a second,
# and one look is a single `stat` on a worker thread.
CHECK_SECONDS = 0.25


def _stamp(path: Path) -> tuple[int, ...] | None:
    """What changes when the file does, a save by rename included; None when there is no file to read."""
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns


_looks: dict[Path, asyncio.Task] = {}  # the look still running at each file


async def _look(path: Path) -> tuple[int, ...] | None:
    """One look at the file, shared by whoever asks while it runs.

    A `stat` can't be called off once its thread has it, so on a disk that stops answering, leaving a
    document and coming back would take another of the server's worker threads each time.
    """
    look = _looks.get(path)
    if look is None:
        look = _looks[path] = asyncio.create_task(asyncio.to_thread(_stamp, path))
        look.add_done_callback(lambda _: _looks.pop(path, None))
    return await asyncio.shield(look)


class OutsideWriteWatch:
    """Looks at one open document's file a few times a second and has the lane take in what changed.

    Not an operating-system change subscription: on a busy Mac one took seconds to open or close, with
    the whole server waiting, and some changes were never reported.
    """

    def __init__(self, path: Path, lane: DocumentLane) -> None:
        self._task = asyncio.create_task(self._run(path, lane), name=f"live-watch:{path.name}")

    async def _run(self, path: Path, lane: DocumentLane) -> None:
        seen: tuple[int, ...] | None = ()  # matches no file, so the first look always has the file checked
        missing = False
        try:
            while True:
                now = await _look(path)
                if lane.closed:
                    return
                # Some programs save by deleting the file and writing it again, so a missing file counts
                # only when the next look misses it too. CORSIA's own writes land here as well; the import
                # compares the file's hash with the document's and does nothing when they match.
                if now != seen and (now is not None or missing):
                    seen = now
                    lane.schedule(lane.take_outside_change)
                missing = now is None
                await asyncio.sleep(CHECK_SECONDS)
        except Exception as error:  # noqa: BLE001 - a lost watch must never affect the open document
            log.warning("Stopped watching %s for outside changes: %s", path.name, error)

    @property
    def ended(self) -> bool:
        """The watch failed or was stopped."""
        return self._task.done()

    async def stop(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


async def follow_focus(entry: LiveEntry, viewer: object, focused: object) -> None:
    """One viewer's document came into or went out of view; watch its file exactly while someone is looking.

    Coming into view also takes in a change written while nobody was looking: a new watch starts by
    checking the file. The watch is started or detached without yielding, so focus frames arriving
    together can't leave two watches or none.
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
    elif gained:
        lane.schedule(lane.take_outside_change)
    elif not entry.lookers and entry.watch is not None:
        stopping, entry.watch = entry.watch, None
    if stopping is not None:
        await stopping.stop()
