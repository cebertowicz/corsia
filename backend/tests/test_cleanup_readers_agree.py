"""Every reader of what cleanup may remove gives one answer for one item.

The readers: the nightly cleanup, the Files list, ``keep_file``, the 7-day sweep of
``working`` folders and the purge of an archived agent's folder. Each is the real one,
and each starts from its own fresh copy of the case, because three of them remove files
and one adds a Keep.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from core import file_cleanup_listed
from core.file_cleanup import run_cleanup
from core.file_cleanup_state import activate
from core.thread_lifecycle import run_retention_sweep
from core.thread_lifecycle_keep import KEPT, NOT_KEPT, PROTECTED, keep_verdicts
from infra.database import get_db
from registry.keep_pane import pane_keep_fields
from registry.keep_store import write_keep
from registry.shared_principals import UI_PRINCIPAL
from tests.cleanup_script_helpers import pause_script, register_script
from tests.file_cleanup_helpers import all_listed, make_file, register
from tests.test_deleters_honor_keep import _worker
from tests.test_keep_file_tool import _keep, _thread, on_the_test_connection, workspace  # noqa: F401  (fixtures)

STARTED = datetime.now(timezone.utc)
#: An unkept item made now is long due, a kept one is not.
SOON = STARTED + timedelta(days=20)


@pytest.fixture
def db(isolated_db, workspace):  # noqa: F811
    connection = get_db()
    connection.execute("DELETE FROM file_cleanup_rollout")
    connection.commit()
    activate(connection, STARTED - timedelta(days=30))
    return connection


def _keep_now(db, path: Path) -> None:
    write_keep(path, kind="agent", by_id="agent", source="manual", db=db, at=STARTED.isoformat())


def _code_copy(db, workspace: Path, folder: Path) -> None:  # noqa: F811
    """Make ``folder`` a registered repository's working copy, as Git records one."""
    home = workspace / "projects" / "example"
    home.mkdir(parents=True)
    make_file(workspace / "repo" / ".git" / "worktrees" / "copy" / "gitdir", str(folder / ".git"))
    db.execute("INSERT INTO projects(id,name,path,status,created_at,updated_at) "
               "VALUES ('p','example',?,'active','t','t')", (str(home),))
    db.execute("INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('p','repo',?)",
               (str(workspace / "repo"),))
    db.commit()


#: Each case: the file, what is done to it, the item it is in, and the answer for that item.
CASES = {
    "plain, in scratch": ("scratch/draft.md", lambda *_: None, "scratch/draft.md", NOT_KEPT),
    "plain, in working": ("working/draft.md", lambda *_: None, "working/draft.md", NOT_KEPT),
    "kept, in scratch": (
        "scratch/trip/notes.md", lambda db, _ws, _agent, file: _keep_now(db, file), "scratch/trip", KEPT),
    "kept, in working": (
        "working/trip/notes.md", lambda db, _ws, _agent, file: _keep_now(db, file), "working/trip", KEPT),
    "beside a kept one": (
        "scratch/draft.md", lambda db, _ws, agent, _file: _keep_now(db, make_file(agent / "scratch" / "kept.md")),
        "scratch/draft.md", NOT_KEPT),
    "kept through the scratch folder": (
        "scratch/trip/notes.md", lambda db, _ws, agent, _file: _keep_now(db, agent / "scratch"), "scratch/trip", KEPT),
    "kept through an old marker on the scratch folder": (
        "scratch/trip/notes.md", lambda _db, _ws, agent, _file: make_file(agent / "scratch" / ".corsia-keep"),
        "scratch/trip", KEPT),
    "registered, in scratch": (
        "scratch/report.md", lambda db, _ws, agent, file: register(db, file, agent.name, retention="durable"),
        "scratch/report.md", KEPT),
    "registered, in working": (
        "working/report.md", lambda db, _ws, agent, file: register(db, file, agent.name, retention="durable"),
        "working/report.md", NOT_KEPT),
    "the person's own": (
        "scratch/trip/mine.md", lambda db, _ws, _agent, file: register(db, file, UI_PRINCIPAL),
        "scratch/trip", PROTECTED),
    "beside the person's own": (
        "scratch/draft.md",
        lambda db, _ws, agent, _file: register(db, make_file(agent / "scratch" / "mine" / "a.md"), UI_PRINCIPAL),
        "scratch/draft.md", NOT_KEPT),
    "a code copy inside": (
        "scratch/trip/copy/main.py", lambda db, ws, _agent, file: _code_copy(db, ws, file.parent),
        "scratch/trip", PROTECTED),
    "beside a code copy": (
        "scratch/draft.md", lambda db, ws, agent, _file: _code_copy(
            db, ws, make_file(agent / "scratch" / "code" / "copy" / "main.py").parent),
        "scratch/draft.md", NOT_KEPT),
    "an active script inside": (
        "scratch/tool/run.py", lambda db, _ws, agent, file: register_script(db, agent.name, file),
        "scratch/tool", KEPT),
    "a paused script inside": (
        "scratch/tool/run.py", lambda db, _ws, agent, file: pause_script(
            db, register_script(db, agent.name, file), STARTED),
        "scratch/tool", KEPT),
    "a script directly in the agent's folder, for scratch": (
        "scratch/draft.md", lambda db, _ws, agent, _file: register_script(db, agent.name, make_file(agent / "run.py")),
        "scratch/draft.md", KEPT),
    "a script directly in the agent's folder, for working": (
        "working/draft.md", lambda db, _ws, agent, _file: register_script(db, agent.name, make_file(agent / "run.py")),
        "working/draft.md", KEPT),
}


@pytest.fixture(params=CASES)
def case(request, db, workspace):  # noqa: F811
    """One case built for an agent archived long enough to be purged at ``SOON``."""
    file, arrange, item, answer = CASES[request.param]
    owner = _thread(db, "owner")
    agent = workspace / ".threads" / _worker(db, owner, SOON)
    made = make_file(agent / file)
    # Something the purge takes in every case, so that it is seen to have run.
    make_file(workspace / ".threads" / _worker(db, owner, SOON) / "working" / "control.md")
    arrange(db, workspace, agent, made)
    db.commit()
    return db, workspace, agent, made, agent / item, answer


def test_the_nightly_cleanup(case, monkeypatch):
    db, _workspace, _agent, file, item, answer = case
    monkeypatch.setattr(file_cleanup_listed, "first_listings", all_listed)

    report = run_cleanup(db, now=SOON)

    assert (item in report.removed) == (answer == NOT_KEPT) == (not file.exists())
    assert report.unread == report.refused == []


def test_the_files_list(case):
    db, _workspace, _agent, file, item, answer = case

    fields = pane_keep_fields(db, {str(file): file.resolve()}, SOON)

    if answer == PROTECTED:
        assert fields == {}
    elif item.is_dir():  # An unkept folder reads unknown; every folder here is kept.
        assert answer == KEPT and fields[str(file)][0] is True
    else:
        assert fields[str(file)][0] is (answer == KEPT)


async def test_the_keep_tool(case, on_the_test_connection):  # noqa: F811
    from tools.keep_file import NOT_AN_ENTRY

    db, workspace, agent, file, item, answer = case  # noqa: F811

    reply = await _keep(file, agent.name, workspace)

    if answer == PROTECTED:
        assert reply == NOT_AN_ENTRY.format(path=str(file))
    else:
        assert json.loads(reply)["entry"] == str(item)


def test_the_sweep_of_working_folders(case):
    db, workspace, agent, file, item, answer = case  # noqa: F811
    db.execute("UPDATE threads SET lifecycle_state='active',archived_at=NULL WHERE id=?", (agent.name,))
    db.execute("DELETE FROM settings WHERE key='file_cleanup'")  # The sweep ends 14 days after the cleanup starts.
    db.commit()

    asked = keep_verdicts(db, workspace, SOON, [item])
    report = run_retention_sweep(db, now=SOON, workspace=workspace)

    assert asked == {item: answer}
    # The sweep takes less than the answer allows: it never looks in ``scratch``, and an older
    # rule of its own spares every durable registration, in ``working`` too.
    durable = db.execute("SELECT 1 FROM artifact_identities WHERE path=? AND retention='durable'", (str(file),))
    spared = item.parent.name == "scratch" or durable.fetchone() is not None
    assert file.exists() == (answer != NOT_KEPT or spared)
    assert report.working_trim_errors == 0


def test_the_purge_of_an_archived_agent(case):
    db, workspace, agent, file, _item, answer = case  # noqa: F811

    report = run_retention_sweep(db, now=SOON, workspace=workspace)

    assert db.execute("SELECT lifecycle_state FROM threads WHERE id=?", (agent.name,)).fetchone()[0] == "purged"
    assert file.exists() == (answer != NOT_KEPT)
    assert report.purge_cleanup_errors == 0
