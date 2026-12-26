"""The cleanup from its start to its first removals, one night at a time through the nightly job.

Approved file keep and cleanup design, project owner's decisions 2026-12-01 and 2026-12-21.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess

from fastapi import HTTPException
import pytest

from api import files_load
from core.file_cleanup_state import is_activated
from jobs import file_cleanup_run as run
from prompts.file_cleanup_text import quoted
from registry import removal_needed
from registry.keep_removals import removed_for_thread
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, agent, db, holding_folders, make_file, make_folder, real_listings, register, removals, state_of,
    workspace,
)
from tests.test_file_cleanup_night import state, thread
from tests.test_file_cleanup_notes import notes
from tests.test_file_cleanup_start import fresh, marked  # noqa: F401  (fixture)

LEAVING = "file_cleanup.leaving"
pytestmark = pytest.mark.usefixtures("real_listings")


def _midday() -> datetime:
    """Now, in a zone where it is about noon, so every night of the test is due and none crosses midnight."""
    now = datetime.now(timezone.utc)
    return now.astimezone(timezone(timedelta(hours=12 - now.hour)))


def _use(folder: Path) -> None:
    """Read and run what is in a folder, changing nothing."""
    assert subprocess.run(["/bin/sh", str(folder / "run.sh")], capture_output=True, check=True).stdout == b"ran\n"
    assert os.listdir(folder) and (folder / "run.sh").read_text()


def test_from_the_start_to_the_first_removals(fresh, workspace, agent):  # noqa: F811
    thread(fresh)
    old = make_folder(agent / "scratch" / "old")
    pointed_to = make_folder(agent / "scratch" / "pointed-to")
    make_file(workspace / "shared" / "page.md", f"Results are in .threads/{AGENT}/scratch/pointed-to/sub/result.txt")
    record = register(fresh, old / "top.txt")
    started = _midday()

    run.run_once(fresh, started, everything=True)

    assert is_activated(fresh) and marked(fresh) == {str(pointed_to)} and removals(fresh) == []
    # Made after the start, then only read and run: that is no change, so it doesn't keep a file.
    used = make_file(agent / "working" / "used" / "run.sh", "echo ran\n").parent
    # Changed last on day 10, when the first 14 days no longer decide.
    late = make_file(agent / "working" / "late.md")
    os.utime(late, ((started + 10 * DAY).timestamp(),) * 2)

    told: dict[int, str] = {}
    left: dict[int, list[str]] = {}
    for night in range(1, 21):
        if used.exists():
            _use(used)
        now = started + night * DAY + timedelta(hours=1)
        said, gone = len(notes(fresh, AGENT, LEAVING)), len(removals(fresh))
        run.run_once(fresh, now, everything=True)
        assert state(fresh, now)[0] == "ok"
        if new := notes(fresh, AGENT, LEAVING)[said:]:
            told[night] = "\n".join(new)
        if new := removals(fresh)[gone:]:
            left[night] = new

    assert {night: set(paths) for night, paths in left.items()} == {14: {str(old), str(used)}, 17: {str(late)}}
    # Each is named on the two nights before it leaves, and on no other.
    for entry, nights in ((used, {12, 13}), (old, {12, 13}), (late, {15, 16})):
        assert {night for night, note in told.items() if quoted(str(entry)) in note} == nights
    assert set(told) == {12, 13, 15, 16}
    assert (pointed_to / "sub" / "result.txt").read_text() == "work" and holding_folders(workspace) == []
    end = started + 21 * DAY
    assert {row["path"] for row in removed_for_thread(fresh, AGENT, end)} <= {str(old), str(used), str(late)}
    assert str(old) in {row["path"] for row in removed_for_thread(fresh, AGENT, end)}
    assert state_of(fresh, record) == "tombstone"

    with pytest.raises(HTTPException):  # Someone looks for it afterwards.
        files_load.read_image_file(str(old / "sub" / "chart.png"), None)
    removal_needed._worker.submit(lambda: None).result(timeout=30)
    (event,) = [json.loads(row[0]) for row in fresh.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.file_cleanup.needed'")]
    assert event["by"] == "person"
