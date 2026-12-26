"""A lesson's answer is checked before ``continuity_edit`` takes the write lock.

Judging a link reads repository policies and can start Git, so other writers would
wait for both. Inside the lock the entry is only checked for a change since.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess

import pytest

from tests.test_checkpoint_placement import _add
from tests.test_context_folder_links import (  # noqa: F401
    HELD,
    LONG,
    MARK,
    TRIAL,
    _answer,
    _linked_capture,
    _linked_destination,
    _relative,
    folders,
    named,
    world,
)
from tests.test_project_fence import ALPHA_AGENT

ENTRY = {"statement": "read it first", "rationale": "r", "source_refs": [{"kind": "file", "reference": "x"}]}
FIELDS = {
    "decision": "stating a fact", "rule": "Read the source first.",
    "second_case": "Quoting a figure.", "not_when": "A guess was asked for.",
}


@pytest.fixture
def agent(named, monkeypatch):  # noqa: F811
    """The folders, a repository pinned to a branch in the same project, and a running checkpoint."""
    from infra.checkpoints import create_running
    from tests.test_continuity_staging import _request

    monkeypatch.setattr("tools.sandbox_config.WORKSPACE", named.workspace)
    repo = named.workspace / "projects" / "alpha" / "source" / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    named.db.execute(
        "INSERT INTO project_repo_policies(project_id,repo_name,repo_path,pinned_branch,protect_base_checkout) "
        "VALUES ('id-alpha','repo',?,'main',1)", (str(repo.resolve()),))
    named.db.execute(
        "INSERT INTO messages (id,thread_id,role,content,created_at,seq) VALUES (?,?,'user','request','t0',1)",
        (f"{ALPHA_AGENT}-m1", ALPHA_AGENT))
    named.db.commit()
    named.entry = _add(named.db, "decisions", ENTRY, ALPHA_AGENT)
    create_running(_request(ALPHA_AGENT, "cp-1"), db=named.db)
    named.db.commit()
    return named


@pytest.fixture
def judged(agent, monkeypatch):
    """Every link judgement and Git start, each with whether another writer had to wait for it."""
    from tools import project_fence, sandbox_config

    path = agent.db.execute("PRAGMA database_list").fetchone()[2]
    seen: list[tuple[str, bool]] = []

    def locked() -> bool:
        other = sqlite3.connect(path, timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
            return False
        except sqlite3.OperationalError:
            return True
        finally:
            other.close()

    def watch(owner, name: str, counts=lambda *_args: True) -> None:
        real = getattr(owner, name)

        def watched(*args, **kwargs):
            if counts(*args):
                seen.append((name, locked()))
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, watched)

    watch(project_fence, "fence_for_thread")
    watch(sandbox_config, "check_repo_write_path")
    watch(subprocess, "run", lambda command, *_rest: command[0] == "git")
    return seen


def _linked(shape: str):
    def build(world):  # noqa: F811
        _linked_destination(world, shape, "own_project", "short\n")
        return _answer(shape), None

    return build


def _room(world):  # noqa: F811
    _linked_destination(world, "context_file", "own_project", LONG)
    remove = {"op": "remove", "start": 4, "end": None, "text": None, "basis": "handled-by",
              "path": _relative(world, "own_project"), "quote": MARK}
    return _answer("context_file"), [remove, {**remove, "start": 5}]


def _offered_trial(world):  # noqa: F811
    _linked_destination(world, "skill_folder", "own_project", "short\n")
    return _answer(
        "skill_file", skill_name="fresh", trial=TRIAL,
        target_file=_relative(world, "own_project"), target_section="Not there"), None


def _held_trial(world):  # noqa: F811
    _linked_capture(world, "folder", "own_project")
    return _answer("skill_file", **HELD), None


CASES = {
    "context_file": _linked("context_file"), "context_folder": _linked("context_folder"),
    "skill_folder": _linked("skill_folder"), "room": _room,
    "offered_trial": _offered_trial, "held_trial": _held_trial,
}


def _save(world, route: str, placement: dict, room=None) -> str:  # noqa: F811
    from tools import continuity

    if route == "checkpoint":
        return continuity._run(ALPHA_AGENT, "review", {
            "entry_id": world.entry, "verdict": "select", "placement": placement, "room": room}, "cp-1")
    verdict = "trial" if placement.get("trial") else "written"
    return continuity._run(ALPHA_AGENT, "place", {
        "entry_id": world.entry, "verdict": verdict, "placement": placement, **FIELDS})


# A chat has no way to answer with room; only a checkpoint's review does.
@pytest.mark.parametrize("route, case", [
    *(("checkpoint", case) for case in CASES), *(("chat", case) for case in CASES if case != "room"),
])
def test_no_link_is_judged_while_other_writers_wait(agent, judged, route, case):
    placement, room = CASES[case](agent)

    reply = _save(agent, route, placement, room)

    assert not reply.startswith("Error"), reply
    names = {name for name, _ in judged}
    assert {"fence_for_thread", "check_repo_write_path", "run"} <= names
    assert [name for name, waited in judged if waited] == []


@pytest.mark.parametrize("route", ["chat", "checkpoint"])
def test_a_closed_link_is_still_refused_and_nothing_is_saved(agent, judged, route):
    _linked_destination(agent, "context_file", "other_project", "short\n")

    reply = _save(agent, route, _answer("context_file"))

    assert "choose another" in reply
    assert _saved(agent) == (None, 0)


def _saved(world) -> tuple:  # noqa: F811
    mark = world.db.execute(
        "SELECT placement_state FROM continuity_entries WHERE thread_id=?", (ALPHA_AGENT,)).fetchone()[0]
    return mark, world.db.execute("SELECT count(*) FROM checkpoint_staged_edits").fetchone()[0]


@pytest.mark.parametrize("change", ["rewritten", "retired"])
def test_an_entry_changed_while_its_answer_was_checked_is_not_queued(agent, monkeypatch, change):
    from core import placement_answer
    from infra.continuity_store import replace_entry, retire_entry

    real = placement_answer.stage

    def stage(*args, **kwargs):
        stored = real(*args, **kwargs)
        named = {"thread_id": ALPHA_AGENT, "history_epoch": 0, "entry_id": agent.entry}
        if change == "rewritten":
            replace_entry(agent.db, **named, body={**ENTRY, "statement": "something else"})
        else:
            retire_entry(agent.db, **named, reason="no longer true", source_ref="message:m1")
        agent.db.commit()
        return stored

    monkeypatch.setattr(placement_answer, "stage", stage)

    reply = _save(agent, "chat", _answer("context_file"))

    assert reply.startswith("Error") and "changed" in reply and "again" in reply
    assert _saved(agent) == (None, 0)


@pytest.mark.parametrize("route", ["chat", "checkpoint"])
def test_a_wording_flag_is_counted_only_with_the_answer_it_belongs_to(agent, monkeypatch, route):
    from infra import placement_marks

    monkeypatch.setattr("core.lesson_corrections.incident_detail_flags", lambda *_args: ("a-date",))

    def flags() -> list:
        return [row[0] for row in agent.db.execute("SELECT flag FROM lesson_placement_checks")]

    placement = _answer("skill_file", trial=TRIAL)
    monkeypatch.setattr(placement_marks, "OUTSTANDING_CAP", 0)
    assert _save(agent, route, placement).startswith("Error")
    assert flags() == []

    monkeypatch.setattr(placement_marks, "OUTSTANDING_CAP", 5)
    assert not _save(agent, route, placement).startswith("Error")
    assert flags() == ["a-date"]
    if route == "checkpoint":
        body = agent.db.execute("SELECT body FROM checkpoint_staged_edits").fetchone()[0]
        assert json.loads(body)["answer"]["placement_check"]["flags"] == ["a-date"]
