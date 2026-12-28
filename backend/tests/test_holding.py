"""A file in a holding folder has not left: nothing may treat it as missing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

import pytest

from core.thread_lifecycle_keep import PROTECTED, keep_verdicts
from registry import moved_files, reconcile, service
from registry.holding import has_holding_prefix, holding_instant, holding_name, is_held, surely_gone
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, STARTED, WHEN, agent, db, make_file, make_folder, register, state_of, workspace,
)


def _hold(path: Path) -> Path:
    """Move an entry aside the way a removal does."""
    holding = path.parent / holding_name(STARTED)
    holding.mkdir()
    path.rename(holding / path.name)
    return holding


def test_a_name_carries_its_instant_exactly():
    at = datetime(2026, 12, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    elsewhere = at.astimezone(timezone(timedelta(hours=-8)))

    assert holding_name(at) == holding_name(elsewhere) == ".corsia-removing-20261203T040506000007Z"
    assert holding_instant(holding_name(at)) == at


@pytest.mark.parametrize("name", [
    ".corsia-removing-", ".corsia-removing-notes", ".corsia-removing-20261203T040506Z",
    ".corsia-removing-20261399T040506000007Z", ".corsia-removing-20261203T040506000007Z.bak",
    ".corsia-removing-20261203T040506000007Z\n",
])
def test_any_other_name_carries_none_and_is_still_set_apart(name):
    assert holding_instant(name) is None and has_holding_prefix(name)


@pytest.mark.parametrize("inside", ["", "sub/result.txt"])
@pytest.mark.parametrize("area", ["working", ""])
def test_a_held_entry_and_what_is_in_it_have_not_gone(agent, area, inside):  # noqa: F811
    entry = make_folder(agent / area / "draft")
    path = entry / inside
    _hold(entry)

    assert is_held(path) and not surely_gone(path)
    assert not is_held(entry.with_name("other")) and surely_gone(entry.with_name("other"))


def test_a_file_that_is_there_or_cannot_be_looked_up_is_not_surely_gone(agent):  # noqa: F811
    there = make_file(agent / "working" / "there.md")
    assert not surely_gone(there)
    there.parent.chmod(0)
    try:
        assert not surely_gone(there.with_name("missing.md"))
    finally:
        there.parent.chmod(0o755)


def test_a_holding_folder_only_counts_in_a_work_area(tmp_path):
    entry = make_file(tmp_path / "documents" / "note.md")
    _hold(entry)

    assert surely_gone(entry)


def test_every_reader_that_retires_a_missing_file_waits_while_it_is_held(db, agent):  # noqa: F811
    path = make_file(agent / "working" / "draft.md")
    artifact = register(db, path)
    holding = _hold(path)

    def retire_missing() -> list:
        return service.retire_missing_temporary_under(agent, parent_thread_id=AGENT, db=db)

    assert reconcile._missing_authoritative(str(path)) == (False, None)
    assert retire_missing() == [] and state_of(db, artifact) == "active"

    (holding / path.name).unlink()  # Control: really gone, and each of them says so.
    assert reconcile._missing_authoritative(str(path)) == (True, None)
    assert retire_missing() and state_of(db, artifact) != "active"


def test_a_moved_file_never_takes_over_the_identity_of_a_held_one(db, agent):  # noqa: F811
    path = make_file(agent / "working" / "draft.md")
    artifact = register(db, path)
    db.execute("UPDATE artifact_identities SET integration='workspace', metadata=? WHERE id=?",
               (json.dumps({"zone": "thread", "last_written_sha256": "digest"}), artifact))
    db.commit()

    def candidates() -> list[str]:
        return [row["id"] for row in moved_files._missing_hash_candidates(db, zone="thread", digest="digest")]

    holding = _hold(path)
    assert candidates() == []
    (holding / path.name).unlink()
    assert candidates() == [artifact]


def test_the_other_removers_never_take_a_holding_folder(db, workspace, agent):  # noqa: F811
    holding = _hold(make_file(agent / "working" / "draft.md"))

    assert keep_verdicts(db, workspace, WHEN, [holding]) == {holding: PROTECTED}


def test_a_work_area_that_cannot_be_listed_is_an_error_and_not_a_no(agent):  # noqa: F811
    area = agent / "working"
    area.chmod(0o311)  # Its files can be looked up, its names cannot be listed.
    try:
        with pytest.raises(PermissionError):
            is_held(area / "missing.md")
        missing, problem = reconcile._missing_authoritative(str(area / "missing.md"))
    finally:
        os.chmod(area, 0o755)
    assert missing is False and problem
