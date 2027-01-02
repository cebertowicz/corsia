"""A removal stopped anywhere never loses a file: it stays listed, or it is under Deleted.

Each stop is a separate process that exits hard at the chosen point, and what
follows runs in one fresh process: open the Files list (its missing-file repair
included), settle what was held, open the list again.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from doc_feedback_helpers import add_comment
from infra.database import write_transaction
from plans import person_comment_task
from registry.keep_removals import record_removal
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    WHEN, db, holding_folders, make_file, make_folder, register, removals, state_of, workspace,
)
from tests.file_cleanup_process import STOPPED
from tests.registry_helpers import make_thread

SCRIPT = Path(__file__).with_name("file_cleanup_process.py")
BEFORE_RECORD = ["holding folder made", "moved", "checked after the move"]
AFTER_RECORD = ["recorded", "half deleted"]


@pytest.fixture
def process(isolated_db, workspace, tmp_path):  # noqa: F811
    """Run one request in a process of its own on this test's database and workspace."""
    state = tmp_path / "state"
    state.mkdir()
    environment = {**os.environ, "CORSIA_WORKSPACE": str(workspace), "CORSIA_STATE_DIR": str(state),
                   "CORSIA_TEST_MODE": "1", "CORSIA_ANALYTICS_DISABLE": "1"}

    def run(*do: str, expected: int = 0, **request) -> list[dict]:
        done = subprocess.run([sys.executable, str(SCRIPT), str(isolated_db), json.dumps({"do": do, **request})],
                              env=environment, cwd=SCRIPT.parents[1], capture_output=True, text=True, timeout=120)
        assert done.returncode == expected, done.stderr[-3000:]
        answers = [line for line in done.stdout.splitlines() if line.startswith("ANSWER ")]
        return json.loads(answers[-1].removeprefix("ANSWER ")) if answers else []

    return run


@pytest.fixture
def document(db, workspace):  # noqa: F811
    """An agent's listed document with a comment task on it: (thread, path, artifact id)."""
    thread = make_thread(db, prefix="cleanup")
    path = make_file(workspace / ".threads" / thread / "working" / "brief.md", "the contents")
    artifact = register(db, path, thread)
    root, _ = add_comment(db, artifact, author_kind="user", author_id=None)
    add_comment(db, artifact, author_id=thread, parent_id=root["id"])
    with write_transaction(db, scope="test_comment_task") as connection:
        assert person_comment_task.reconcile(connection, artifact)
    db.commit()
    return thread, path, artifact


def _stopped(process, point: str) -> None:
    assert process("remove", expected=STOPPED, stop=point, now=WHEN.isoformat()) == []


def test_a_stop_between_the_move_and_the_record_keeps_the_row_the_registration_and_the_task(
        db, workspace, process, document):  # noqa: F811
    thread, path, artifact = document
    _stopped(process, "checked after the move")
    assert not path.exists() and len(holding_folders(workspace)) == 1

    unsettled, settled, after = process("look", "settle", "look", thread=thread)

    assert unsettled["listed"] == [artifact] and unsettled["deleted"] == []
    assert unsettled["states"][artifact] == "active"
    assert unsettled["tasks"] == {artifact: "pending"}

    assert settled["put_back"] == [str(path)]
    assert after == unsettled
    assert path.read_text() == "the contents"
    assert holding_folders(workspace) == [] and removals(db) == []


@pytest.mark.parametrize("point", BEFORE_RECORD)
def test_a_stop_before_the_record_leaves_the_file_listed_and_settling_returns_it(
        db, workspace, process, document, point):  # noqa: F811
    thread, path, artifact = document
    _stopped(process, point)

    before, settled, after = process("look", "settle", "look", thread=thread)

    for seen in (before, after):
        assert seen["listed"] == [artifact] and seen["deleted"] == []
        assert seen["tasks"] == {artifact: "pending"}
    assert settled["finished"] == [] and settled["held"] == []
    assert path.read_text() == "the contents"
    assert holding_folders(workspace) == []


@pytest.mark.parametrize("point", AFTER_RECORD)
@pytest.mark.parametrize("kind", ["file", "folder"])
def test_a_stop_after_the_record_leaves_it_under_deleted_and_settling_finishes(
        db, workspace, process, document, point, kind):  # noqa: F811
    thread, path, artifact = document
    if kind == "folder":  # The listed document is inside a folder, which leaves whole.
        folder = make_folder(path.with_name("folder"))
        inside = make_file(folder / "listed.md")
        path.unlink()
        path, artifact = folder, register(db, inside, thread)
    _stopped(process, point)

    before, settled, after = process("look", "settle", "look", thread=thread)

    for seen in (before, after):
        assert artifact not in seen["listed"] and seen["deleted"] == [str(path)]
    bytes_were_left = not (kind == "file" and point == "half deleted")
    assert settled["finished"] == ([str(path)] if bytes_were_left else [])
    assert not path.exists() and holding_folders(workspace) == []
    assert removals(db) == [str(path)]


@pytest.mark.parametrize("point", ["checked after the move", "recorded"])
def test_a_new_file_made_before_a_restart_settles_survives_with_its_registration(
        db, workspace, process, document, point):  # noqa: F811
    thread, path, artifact = document
    _stopped(process, point)
    make_file(path, "the new file")
    new = register(db, path, thread)

    settled, seen = process("settle", "look", thread=thread)

    assert path.read_text() == "the new file"
    assert seen["listed"] == [new] and state_of(db, new) == "active"
    if point == "recorded":
        assert settled["finished"] == [str(path)] and seen["deleted"] == [str(path)]
        assert holding_folders(workspace) == []
    else:  # Its name is taken, so the old file waits where it is.
        (holding,) = holding_folders(workspace)
        assert settled["held"] == [str(holding / path.name)] and seen["deleted"] == []
        assert (holding / path.name).read_text() == "the contents"


def test_an_old_record_of_the_same_path_never_deletes_a_held_file(db, workspace, process, document):  # noqa: F811
    _thread, path, _artifact = document
    record_removal(path, owner_thread_id=None, is_folder=False, db=db,
                   now=datetime.now(timezone.utc) - timedelta(days=10))
    _stopped(process, "checked after the move")

    (settled,) = process("settle")

    assert settled["put_back"] == [str(path)] and settled["finished"] == []
    assert path.read_text() == "the contents"
