"""What keeps a project or workspace lesson from being published (#4444).

A proposal is a GitHub issue. None is filed from a Local only thread or
project, from a thread that was once in such a project, or in a repository
GitHub does not report as private; the lesson stays with its thread and its next
review shows why. A filed issue names no thread.
"""

from __future__ import annotations

import json
import subprocess
import threading

import pytest

from tests.test_checkpoint_placement import (  # noqa: F401 -- worker_env is a fixture
    _add,
    _drain,
    _lesson,
    _mark,
    _place_queued,
    _raw,
    worker_env,
)

_RULE = "Keep every commit small."


def _thread_is_local_only(db) -> None:
    db.execute("UPDATE threads SET local_only=1 WHERE id='thread-1'")
    db.commit()


def _project_is_local_only(db) -> None:
    db.execute(
        "INSERT INTO projects (id,name,path,created_at,updated_at) "
        "VALUES ('p1','P','p1','t0','t0')"
    )
    db.execute(
        "INSERT INTO project_inference_policies (project_id,cloud_models_off) VALUES ('p1',1)"
    )
    db.execute("UPDATE threads SET project_id='p1' WHERE id='thread-1'")
    db.commit()


def _thread_left_a_local_only_project(db) -> None:
    """The move the project writers make: the cut, then the new project."""
    from infra.project_fence import record_local_only_cut

    _project_is_local_only(db)
    record_local_only_cut(db, thread_id="thread-1", from_project_id="p1")
    db.execute("UPDATE threads SET project_id=NULL WHERE id='thread-1'")
    db.commit()


def _cut(db) -> int | None:
    return db.execute("SELECT local_only_cut_seq FROM threads WHERE id='thread-1'").fetchone()[0]


def _thread_with_messages_left(db) -> None:
    db.execute(
        "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
        "VALUES ('moved-m1','thread-1','user','hello','t0',901)"
    )
    _thread_left_a_local_only_project(db)
    assert _cut(db) == 901


def _thread_without_messages_left(db) -> None:
    db.execute("DELETE FROM messages WHERE thread_id='thread-1'")
    _thread_left_a_local_only_project(db)
    assert _cut(db) == 0


LOCAL_ONLY = pytest.mark.parametrize("make_local", [
    _thread_is_local_only, _project_is_local_only,
    _thread_with_messages_left, _thread_without_messages_left,
])


@pytest.fixture
def github(worker_env):
    """A registered repository and a ``gh`` that records what it is sent."""
    monkeypatch = worker_env[-1]
    sent: list[tuple[list[str], str | None]] = []
    answer = {"visibility": "PRIVATE", "code": 0, "issues": [], "workers": set()}

    def run_gh(args, *, input_text=None, timeout=30.0):
        sent.append((args, input_text))
        answer["workers"].add(threading.current_thread().name)
        if args[:2] == ["repo", "view"]:
            return subprocess.CompletedProcess(args, answer["code"], f"{answer['visibility']}\n", "")
        out = json.dumps(answer["issues"]) if args[:2] == ["issue", "list"] else "https://x/1\n"
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr("connections.github_run.run_gh", run_gh)
    monkeypatch.setattr(
        "core.placement_proposal.backlog_target",
        lambda db, project_id: ("lane:context", "owner/repo"),
    )
    monkeypatch.setattr("core.placement_proposal.resolvable_ref", lambda *a, **k: True)
    return sent, answer


def _select_proposal(select) -> int:
    return select(
        {**_lesson("prefer small commits"), "rationale": "r"},
        placement=_raw(q1="project", text=_RULE),
    )


def _shown_at_next_review(db, entry: int) -> str:
    from infra.review_queue import review_queue

    row = db.execute(
        "SELECT entry_id,revision,field FROM continuity_entries WHERE entry_id=?", (entry,)
    ).fetchone()
    (offered,) = review_queue(db, "thread-1", 0, [dict(row)])
    return offered["kept_reason"] or ""


@LOCAL_ONLY
async def test_the_worker_sends_nothing_from_a_local_only_owner(worker_env, github, make_local) -> None:
    """The setting can be turned on after the proposal was accepted."""
    worker, db, _, _, select, _ = worker_env
    sent, _ = github
    entry = _select_proposal(select)
    make_local(db)

    await _drain(worker)

    assert sent == []
    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("active", "stays")
    assert "Local only" in _shown_at_next_review(db, entry)


@LOCAL_ONLY
def test_a_local_only_owner_is_told_when_it_proposes(worker_env, make_local) -> None:
    from infra.continuity_store import ContinuityError

    _, db, _, _, _, _ = worker_env
    make_local(db)
    entry = _add(db, "decisions", {**_lesson("prefer small commits"), "rationale": "r"})

    with pytest.raises(ContinuityError, match="Local only.*q1 agent"):
        _place_queued(db, {
            "entry_id": entry, "verdict": "proposed",
            "placement": _raw(q1="project", text=_RULE),
        })

    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("active", None)


@pytest.mark.parametrize("visibility", ["PUBLIC", "INTERNAL", ""])
async def test_nothing_is_filed_in_a_repository_not_reported_private(
    worker_env, github, visibility,
) -> None:
    worker, db, _, _, select, _ = worker_env
    sent, answer = github
    answer["visibility"] = visibility
    entry = _select_proposal(select)

    await _drain(worker)

    assert [args[:2] for args, _ in sent] == [["issue", "list"], ["repo", "view"]]
    assert _RULE not in json.dumps(sent)
    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("active", "stays")
    assert "private" in _shown_at_next_review(db, entry)


@pytest.mark.parametrize("target", [(None, "owner/repo"), ("lane:context", None)])
async def test_a_lesson_with_no_backlog_to_go_to_stays_with_its_reason(
    worker_env, github, target,
) -> None:
    """Neither the lead agent's label nor the repository can be guessed (#5365)."""
    worker, db, _, _, select, monkeypatch = worker_env
    sent, _ = github
    monkeypatch.setattr("core.placement_proposal.backlog_target", lambda db, project_id: target)
    entry = _select_proposal(select)

    await _drain(worker)

    assert sent == []
    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("active", "stays")
    assert _shown_at_next_review(db, entry) == (
        "Not proposed: this project has no backlog set up for lessons, so nothing was filed."
    )


async def test_an_unreadable_repository_gets_nothing_and_the_lesson_is_offered_again(
    worker_env, github,
) -> None:
    worker, db, _, _, select, _ = worker_env
    sent, answer = github
    answer["code"] = 1
    entry = _select_proposal(select)

    await _drain(worker)

    assert [args[:2] for args, _ in sent] == [["issue", "list"], ["repo", "view"]]
    assert _RULE not in json.dumps(sent)
    marked = _mark(db, entry)
    assert (marked["state"], marked["placement_state"]) == ("active", None)


async def test_a_private_repository_gets_the_rule_and_no_thread_id(worker_env, github) -> None:
    worker, db, _, _, select, _ = worker_env
    sent, answer = github
    entry = _select_proposal(select)

    await _drain(worker)

    assert [args[:2] for args, _ in sent] == [["issue", "list"], ["repo", "view"], ["issue", "create"]]
    assert not any(name.startswith("db") for name in answer["workers"])
    assert _RULE in sent[-1][1]
    assert "thread-1" not in json.dumps(sent)
    marked = _mark(db, entry)
    assert (marked["placement_state"], marked["placement_detail"]) == ("proposed", "https://x/1")


@pytest.mark.parametrize("visibility", ["PRIVATE", "PUBLIC"])
async def test_a_lesson_already_filed_keeps_its_issue(worker_env, github, visibility) -> None:
    """Also once the repository is no longer private."""
    from core.placement_proposal import issue_marker

    worker, db, _, _, select, _ = worker_env
    sent, answer = github
    answer["visibility"] = visibility
    entry = _select_proposal(select)
    revision = db.execute(
        "SELECT revision FROM continuity_entries WHERE entry_id=?", (entry,)
    ).fetchone()[0]
    answer["issues"] = [
        {"url": f"https://x/{owner}", "body": f"Rule.\n\n{issue_marker(owner, entry, revision)}\n"}
        for owner in ("thread-10", "thread-1")
    ]

    await _drain(worker)

    assert [args[:2] for args, _ in sent] == [["issue", "list"]]
    assert "thread-1" not in json.dumps(sent)
    marked = _mark(db, entry)
    assert (marked["placement_state"], marked["placement_detail"]) == ("proposed", "https://x/thread-1")


def test_a_thread_that_cannot_be_read_is_local_only(worker_env) -> None:
    from core.placement_proposal import is_local_only

    _, db, _, _, _, _ = worker_env
    assert is_local_only(db, "no-such-thread")
    assert not is_local_only(db, "thread-1")


def test_many_threads_are_judged_as_each_alone_is(worker_env) -> None:
    from core.placement_proposal import is_local_only, local_only_threads

    _, db, _, _, _, _ = worker_env
    asked = ["thread-1", "no-such-thread"]
    for change in (lambda _db: None, _project_is_local_only, _thread_is_local_only):
        change(db)
        assert local_only_threads(db, asked) == {thread for thread in asked if is_local_only(db, thread)}
