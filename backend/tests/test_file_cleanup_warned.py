"""Which agent is warned about an agent's files, and that this agent, and no other, may keep them.

Each case builds the agents, asks who is warned, and then makes the real Keep call as
that agent and as the next one up. ``core.file_cleanup_warned`` is imported inside each
test, so without it every test fails by its own name.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import NamedTuple

import pytest

from infra.corsia_agent import set_corsia_agent
from tests.test_keep_file_tool import (  # noqa: F401
    _file, _keep, _marks, _project, _thread, db, on_the_test_connection, workspace,
)

SPAWNED, PARENT = "spawned_by", "parent_thread_id"


class Case(NamedTuple):
    folder: Path
    reader: str
    refused: str  # the next agent up that Keep must refuse


@pytest.fixture
def corsia(db):
    agent = _thread(db, "corsia")
    set_corsia_agent(agent, db=db)
    return agent


def finish(db, *agents, status="finished"):
    for agent in agents:
        db.execute("UPDATE threads SET agent_status=? WHERE id=?", (status, agent))
    db.commit()


def chain(db, *names, link=SPAWNED, projects=None):
    """Agents each started by the next one, the first being the owner of the files."""
    agents = [_thread(db, name, project=(projects or {}).get(name)) for name in names]
    for agent, above in zip(agents, agents[1:]):
        db.execute(f"UPDATE threads SET {link}=? WHERE id=?", (above, agent))
    db.commit()
    return agents


def folder_of(root, agent):
    return _file(root, agent, "notes.md").parent


def active_owner(db, workspace, corsia):
    owner, _parent, grand = chain(db, "owner", "parent", "grand")
    return Case(folder_of(workspace, owner), owner, grand)


def active_parent(link):
    def build(db, workspace, corsia):
        owner, parent, grand = chain(db, "owner", "parent", "grand", link=link)
        finish(db, owner)
        return Case(folder_of(workspace, owner), parent, grand)
    return build


def two_finished_levels(db, workspace, corsia):
    owner, parent, grand, above = chain(db, "owner", "parent", "grand", "above")
    finish(db, owner, parent)
    return Case(folder_of(workspace, owner), grand, above)


def paused_parent(db, workspace, corsia):
    owner, parent, grand, above = chain(db, "owner", "parent", "grand", "above")
    finish(db, owner)
    finish(db, parent, status="inactive")
    return Case(folder_of(workspace, owner), grand, above)


def archived_parent(db, workspace, corsia):
    owner, parent, grand, above = chain(db, "owner", "parent", "grand", "above")
    finish(db, owner)
    db.execute("UPDATE threads SET lifecycle_state='archived' WHERE id=?", (parent,))
    db.commit()
    return Case(folder_of(workspace, owner), grand, above)


def nobody_active_above(db, workspace, corsia):
    owner, parent, grand = chain(db, "owner", "parent", "grand")
    finish(db, owner, parent, grand)
    return Case(folder_of(workspace, owner), corsia, grand)


def missing_row_above(db, workspace, corsia):
    owner, stranger = _thread(db, "owner"), _thread(db, "stranger")
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("UPDATE threads SET spawned_by='gone' WHERE id=?", (owner,))
    finish(db, owner)
    return Case(folder_of(workspace, owner), corsia, stranger)


def no_thread_row(db, workspace, corsia):
    return Case(folder_of(workspace, "nobody"), corsia, _thread(db, "stranger"))


def loop(db, workspace, corsia):
    owner, parent, grand = chain(db, "owner", "parent", "grand")
    db.execute("UPDATE threads SET spawned_by=? WHERE id=?", (parent, grand))
    finish(db, owner, parent, grand)
    return Case(folder_of(workspace, owner), corsia, grand)


def parent_in_another_project(db, workspace, corsia):
    """The active parent is in another project, so the next one up, in the files' own project, is asked."""
    alpha = _project(db, workspace, "alpha")
    _project(db, workspace, "beta")
    owner, parent, grand = chain(db, "owner", "parent", "grand",
                                 projects={"owner": "alpha", "parent": "beta", "grand": "alpha"})
    finish(db, owner)
    return Case(folder_of(alpha, owner), grand, parent)


def only_a_parent_in_another_project(db, workspace, corsia):
    alpha = _project(db, workspace, "alpha")
    _project(db, workspace, "beta")
    owner, parent = chain(db, "owner", "parent", projects={"owner": "alpha", "parent": "beta"})
    finish(db, owner)
    return Case(folder_of(alpha, owner), corsia, parent)


def conducted(db, workspace, name, *, active=True):
    root = _project(db, workspace, name)
    lead = _thread(db, f"{name}-lead", project=name)
    db.execute("UPDATE projects SET conductor_thread_id=? WHERE id=?", (lead, name))
    finish(db, *([] if active else [lead]))
    return root, lead


def the_projects_conductor(db, workspace, corsia):
    """Nobody above may open the files, so the conductor of their project is asked before the CORSIA agent."""
    alpha, lead = conducted(db, workspace, "alpha")
    _project(db, workspace, "beta")
    owner, parent = chain(db, "owner", "parent", projects={"owner": "alpha", "parent": "beta"})
    finish(db, owner)
    return Case(folder_of(alpha, owner), lead, corsia)


def a_conductor_not_active(db, workspace, corsia):
    alpha, lead = conducted(db, workspace, "alpha", active=False)
    owner = _thread(db, "owner", project="alpha")
    finish(db, owner)
    return Case(folder_of(alpha, owner), corsia, lead)


def an_agent_above_before_the_conductor(db, workspace, corsia):
    alpha, lead = conducted(db, workspace, "alpha")
    owner, parent = chain(db, "owner", "parent", projects={"owner": "alpha", "parent": "alpha"})
    finish(db, owner)
    return Case(folder_of(alpha, owner), parent, lead)


def an_active_agents_folder_in_a_project_it_left(db, workspace, corsia):
    alpha, lead = conducted(db, workspace, "alpha")
    _project(db, workspace, "beta")
    owner = _thread(db, "owner", project="beta")
    return Case(folder_of(alpha, owner), lead, corsia)


def the_corsia_agents_own(db, workspace, corsia):
    above = _thread(db, "above")
    db.execute("UPDATE threads SET spawned_by=? WHERE id=?",
               (_thread(db, "middle", parent=above), corsia))
    db.commit()
    return Case(folder_of(workspace, corsia), corsia, above)


def left_in_another_project(db, workspace, *, parent_in, active=False):
    alpha, lead = conducted(db, workspace, "alpha")
    owner, parent = chain(db, "owner", "parent", projects={"parent": parent_in})
    finish(db, *([] if active else [owner]))
    return folder_of(alpha, owner), parent, lead


def folder_in_the_wrong_project(db, workspace, corsia):
    """A finished agent's folder in a project it isn't in still goes to the agent above it first."""
    folder, parent, lead = left_in_another_project(db, workspace, parent_in="alpha")
    return Case(folder, parent, lead)


def wrong_project_closed_to_the_agent_above(db, workspace, corsia):
    _project(db, workspace, "beta")
    folder, parent, lead = left_in_another_project(db, workspace, parent_in="beta")
    return Case(folder, lead, parent)


def wrong_project_of_an_active_agent(db, workspace, corsia):
    """An agent that moved and is still active hasn't finished, so nobody above it is asked."""
    folder, parent, lead = left_in_another_project(db, workspace, parent_in="alpha", active=True)
    return Case(folder, lead, parent)


CASES = {
    "active owner": active_owner,
    "active parent by spawned_by": active_parent(SPAWNED),
    "active parent by parent_thread_id": active_parent(PARENT),
    "two finished levels": two_finished_levels,
    "paused parent": paused_parent,
    "archived parent": archived_parent,
    "nobody active above": nobody_active_above,
    "missing row above": missing_row_above,
    "no thread row": no_thread_row,
    "a loop": loop,
    "parent in another project": parent_in_another_project,
    "only a parent in another project": only_a_parent_in_another_project,
    "the project's conductor": the_projects_conductor,
    "a conductor not active": a_conductor_not_active,
    "an agent above before the conductor": an_agent_above_before_the_conductor,
    "an active agent's folder in a project it left": an_active_agents_folder_in_a_project_it_left,
    "the CORSIA agent's own": the_corsia_agents_own,
    "folder in the wrong project": folder_in_the_wrong_project,
    "wrong project, closed to the agent above": wrong_project_closed_to_the_agent_above,
    "wrong project, agent still active": wrong_project_of_an_active_agent,
}


@pytest.mark.parametrize("name", CASES)
async def test_the_agent_warned_may_keep_the_files_and_the_next_one_up_may_not(
        db, workspace, corsia, on_the_test_connection, name):
    from tools.keep_file import NOT_YOURS

    case = CASES[name](db, workspace, corsia)
    path = case.folder / "notes.md"
    refusal = NOT_YOURS.format(path=str(path))

    assert await _keep(path, case.refused, workspace) == refusal
    assert _marks(db) == []
    assert (kept := await _keep(path, case.reader, workspace)) != refusal
    assert json.loads(kept)["entry"] == str(path)
    [mark] = _marks(db)
    assert mark["kept_by_id"] == case.reader

    from core.file_cleanup_warned import WarnedAgents

    assert WarnedAgents(db).agent_for(case.folder) == case.reader


async def test_an_agent_that_starts_again_is_warned_itself_and_the_one_above_is_refused(
        db, workspace, corsia, on_the_test_connection):
    from tools.keep_file import NOT_YOURS

    owner, parent, grand = chain(db, "owner", "parent", "grand")
    finish(db, owner, parent)
    path = folder_of(workspace, owner) / "notes.md"
    assert await _keep(path, grand, workspace) != NOT_YOURS.format(path=str(path))
    finish(db, owner, status="active")
    assert await _keep(path, grand, workspace) == NOT_YOURS.format(path=str(path))
    assert json.loads(await _keep(path, parent, workspace))["entry"] == str(path)  # A direct worker's, as before.


@pytest.mark.parametrize("on_a_local_model", [False, True])
async def test_the_corsia_agent_is_not_warned_of_a_local_only_projects_files(
        db, workspace, corsia, on_the_test_connection, on_a_local_model):
    from core.file_cleanup_warned import WarnedAgents
    from tools.keep_file import NOT_YOURS

    secret = _project(db, workspace, "secret")
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('secret',1)")
    owner = _thread(db, "owner", project="secret")
    finish(db, owner)
    path = folder_of(secret, owner) / "notes.md"
    db.execute("UPDATE threads SET local_only=? WHERE id=?", (int(on_a_local_model), corsia))
    db.commit()
    assert WarnedAgents(db).agent_for(path.parent) is None
    for name in (path, path.with_name("missing.md")):  # The refusal is the same whether or not the file is there.
        assert await _keep(name, corsia, workspace) == NOT_YOURS.format(path=str(name))
    assert _marks(db) == []


async def test_when_who_is_warned_cannot_be_read_keep_is_refused_and_says_to_check_again(
        db, workspace, corsia, on_the_test_connection, monkeypatch):
    from tools import project_fence
    from tools.keep_file import INVENTORY_UNAVAILABLE

    owner, parent, grand = chain(db, "owner", "parent", "grand")
    finish(db, owner, parent)
    path = folder_of(workspace, owner) / "notes.md"

    def unreadable(*_args, **_kwargs):
        raise sqlite3.OperationalError("private")

    with monkeypatch.context() as patch:
        patch.setattr(project_fence, "fence_for_thread", unreadable)
        for name in (path, path.with_name("missing.md")):  # The same whether or not the file is there.
            assert await _keep(name, grand, workspace) == INVENTORY_UNAVAILABLE.format(path=str(name))
    assert _marks(db) == []
    assert json.loads(await _keep(path, grand, workspace))["entry"] == str(path)  # It can be read again.


@pytest.mark.parametrize("gone", ["archived", "paused", "deleted"])
def test_a_corsia_agent_that_is_gone_is_not_the_one_warned(db, workspace, corsia, gone):
    """Its designation outlives it, and a note to it would count as a warning nobody can read."""
    from core.file_cleanup_warned import WarnedAgents, find_warnings

    owner = _thread(db, "owner")
    finish(db, owner)
    folder = folder_of(workspace, owner)
    assert WarnedAgents(db).agent_for(folder) == corsia
    if gone == "archived":
        db.execute("UPDATE threads SET lifecycle_state='archived' WHERE id=?", (corsia,))
    elif gone == "paused":
        finish(db, corsia, status="inactive")
    else:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("DELETE FROM threads WHERE id=?", (corsia,))
    db.commit()
    assert WarnedAgents(db).agent_for(folder) is None
    leaves = "2027-01-04T12:00:00+00:00"
    warned = find_warnings(db, {owner: {str(folder / "notes.md"): (leaves, False, leaves)}})
    assert (warned.by_reader, warned.unwarned) == ({}, 1)


def test_there_may_be_nobody_to_warn(db, workspace):
    from core.file_cleanup_warned import WarnedAgents

    owner = _thread(db, "owner")
    finish(db, owner)
    folder = folder_of(workspace, owner)
    assert WarnedAgents(db).agent_for(folder) is None  # No CORSIA agent is set.
    set_corsia_agent(_thread(db, "corsia"), db=db)
    agents = WarnedAgents(db)
    assert agents.agent_for(folder) is not None
    assert agents.agent_for(folder.with_name(owner.upper())) is None


def test_a_folder_with_no_agent_is_answered_without_reading_every_thread(db, workspace, corsia):
    from core.file_cleanup_warned import WarnedAgents

    asked: list[str] = []
    db.set_trace_callback(asked.append)
    assert WarnedAgents(db).agent_for(folder_of(workspace, "Nobody")) == corsia
    db.set_trace_callback(None)
    plans = [" ".join(row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}"))
             for sql in asked if "FROM threads" in sql]
    assert plans and not any("SCAN" in plan for plan in plans), plans
