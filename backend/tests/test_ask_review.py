"""When a lead is woken to review the person's Activity, and when it isn't.

Each ask is raised by its real producer and placed through ``attention_rank``. Every sweep is the
continuation runner's own call, with no connection passed in, so what is tested is what ships.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from infra.database import write_transaction
from plans import ask_review, service
from registry.priorities_ownership import agent_priorities_files
from tests.test_agent_later_asks import _decision_ask, _task_ask
from tests.test_later_pile_lead import WHY, _his, _shown, rank  # noqa: F401
from tests.test_later_pile_places import _DbProxy, db, person  # noqa: F401

START = datetime.now(timezone.utc).replace(microsecond=0)


def _at(**ahead) -> str:
    return (START + timedelta(**ahead)).isoformat()


class _Sweeps:
    """The runner's sweep, the lead's priorities file and the wakes it was sent."""

    def __init__(self, db, runner, source, priorities):  # noqa: F811
        self.db, self.runner, self.source, self.priorities = db, runner, source, priorities

    def __call__(self, **ahead) -> list[str]:
        return self.runner._prepare(_at(**ahead), [self.source], None)

    def save_priorities(self, **ahead) -> None:
        self.priorities.parent.mkdir(parents=True, exist_ok=True)
        self.priorities.write_text("1. Ship the release\n")
        saved = (START + timedelta(**ahead)).timestamp()
        os.utime(self.priorities, (saved, saved))

    def wakes(self) -> list[str]:
        return [row["content"] for row in self.db.execute(
            "SELECT content FROM messages WHERE thread_id='lead'"
            " AND json_extract(metadata,'$.event_type')='plan.activity_review' ORDER BY rowid")]

    def read_through(self, *keys: str, **ahead) -> None:
        """The lead reads its open review from first page to last."""
        with write_transaction(self.db, scope="test") as tx:
            covers = ask_review.basis(tx, "user", keys)
            assert ask_review.start(tx, "user", "project", lead_id="lead", covers=covers, pages="1", now=_at(**ahead))
            assert ask_review.turn_page(tx, "user", "project", lead_id="lead", pages=None, now=_at(**ahead))


@pytest.fixture
def sweep(db, rank, monkeypatch, tmp_path):  # noqa: F811
    import infra.database
    from automation.continuation import runner
    from automation.continuation.sources import activity_ranking
    from infra import config
    from infra.platform_paths import WorkspaceSelection

    monkeypatch.setattr(config, "WORKSPACE", str(tmp_path))
    monkeypatch.setattr(config, "WORKSPACE_SELECTION", WorkspaceSelection(
        workspace_id="test-workspace", root=tmp_path.resolve(), name="Test workspace"))
    (tmp_path / "projects" / "project").mkdir(parents=True)
    for module in (infra.database, runner, activity_ranking):
        monkeypatch.setattr(module, "get_db", lambda: _DbProxy(db))
    monkeypatch.setattr(activity_ranking, "_failing", {})

    def failed(*args, **_kwargs):
        raise AssertionError(f"a sweep failed: {args}")
    monkeypatch.setattr(activity_ranking.logger, "exception", failed)
    monkeypatch.setattr(runner.logger, "exception", failed)
    sweeps = _Sweeps(db, runner, activity_ranking.ActivityRankingSource(),
                     agent_priorities_files("lead", workspace=tmp_path, db=db)[0])
    sweeps.save_priorities(days=-1)
    return sweeps


def _set_aside(db, rank, key: str) -> None:  # noqa: F811
    """The lead moves an ask to the person's Later, and it is there."""
    rank("place", key=_shown(rank, key), place="later", reason=WHY)
    assert db.execute("SELECT lead_place FROM ask_places WHERE ask_key=?", (key,)).fetchone()["lead_place"] == "later"


def _today_empty(db) -> int:  # noqa: F811
    return db.execute("SELECT today_empty FROM activity_rank_nudges WHERE scope='project'").fetchone()["today_empty"]


def _reviewed(db, sweep, rank) -> str:  # noqa: F811
    """One ask, set aside by the lead during a first review that is now over."""
    key = _task_ask(db)["key"]
    assert sweep() == ["lead"]
    _set_aside(db, rank, key)
    sweep.read_through(key, minutes=1)
    assert sweep(minutes=2) == [] and _today_empty(db)  # Today emptied, but nothing has changed since
    return key


def test_a_list_never_reviewed_wakes_its_lead_once(db, sweep):  # noqa: F811
    _task_ask(db)
    assert sweep() == ["lead"]
    assert sweep(minutes=1) == sweep(days=6) == []
    [wake] = sweep.wakes()
    assert "(first review of this list)" in wake and "attention_rank read with review: true" in wake


def test_a_review_nobody_read_is_sent_again_after_a_week(db, sweep):  # noqa: F811
    _task_ask(db)
    sweep()
    assert sweep(days=7, minutes=1) == ["lead"]
    assert sweep(days=8) == []
    assert len(sweep.wakes()) == 2


@pytest.mark.parametrize("lacks", ["an ask", "a priorities file", "a running plan", "a turn: it is paused"])
def test_a_lead_that_could_not_judge_is_not_woken(db, sweep, monkeypatch, lacks):  # noqa: F811
    from automation.continuation.sources import activity_ranking

    if lacks != "an ask":
        _task_ask(db)
    if lacks == "a priorities file":
        sweep.priorities.unlink()
    elif lacks == "a running plan":
        plan = service.ensure_plan("thread", "lead", db=db)
        db.execute("UPDATE plans SET state='paused' WHERE id=?", (plan.id,))
        db.commit()
    elif lacks.startswith("a turn"):
        monkeypatch.setattr(activity_ranking, "thread_paused_since", lambda _db, _thread: _at())
    assert sweep() == sweep(minutes=1) == [] and sweep.wakes() == []


def test_the_next_review_is_a_week_after_the_last_page(db, sweep, rank):  # noqa: F811
    _reviewed(db, sweep, rank)
    assert sweep(days=7) == []
    assert sweep(days=7, minutes=2) == ["lead"]
    assert "(weekly)" in sweep.wakes()[-1]


def test_a_priorities_file_saved_since_the_review_started_opens_one(db, sweep, rank):  # noqa: F811
    _reviewed(db, sweep, rank)
    sweep.save_priorities(minutes=3)
    assert sweep(minutes=4) == ["lead"]
    assert "(priorities changed: PRIORITIES.md)" in sweep.wakes()[-1]


def test_a_priorities_save_during_an_open_review_is_found_when_it_ends(db, sweep):  # noqa: F811
    key = _task_ask(db)["key"]
    sweep()
    with write_transaction(db, scope="test") as tx:
        ask_review.start(tx, "user", "project", lead_id="lead", covers=ask_review.basis(tx, "user", [key]),
                         pages="1", now=_at(minutes=1))
    sweep.save_priorities(minutes=2)
    assert sweep(minutes=3) == []
    with write_transaction(db, scope="test") as tx:
        ask_review.turn_page(tx, "user", "project", lead_id="lead", pages=None, now=_at(minutes=4))
    assert sweep(minutes=5) == ["lead"]


def test_today_emptying_opens_a_review_only_when_an_ask_changed(db, sweep, rank):  # noqa: F811
    _reviewed(db, sweep, rank)
    new = _decision_ask(db)
    assert sweep(minutes=3) == [] and not _today_empty(db)
    _set_aside(db, rank, new["key"])
    assert sweep(minutes=4) == ["lead"]
    assert "(Today is empty)" in sweep.wakes()[-1]


def test_today_emptied_by_the_persons_own_moves_wakes_no_one(db, sweep, rank):  # noqa: F811
    """The person's own Later is final, so a lead with nothing it can move has nothing to review."""
    key = _task_ask(db)["key"]
    sweep()
    sweep.read_through(minutes=1)  # it covered nothing, so the ask counts as new since
    assert sweep(minutes=2) == []
    _his(db, key, "later")
    assert sweep(minutes=3) == [] and _today_empty(db)


@pytest.mark.parametrize("last", ["still open", "over"])
def test_a_new_lead_gets_its_own_first_review(db, sweep, rank, last):  # noqa: F811
    if last == "over":
        _reviewed(db, sweep, rank)
    else:
        _task_ask(db)
        sweep()
    db.execute("UPDATE projects SET conductor_thread_id='other' WHERE id='project'")
    db.commit()
    assert sweep(minutes=3) == ["other"]
    assert sweep(minutes=4) == []


def test_only_a_due_look_sorts_owners_and_only_an_emptied_today_reads_versions(db, sweep, rank, monkeypatch):  # noqa: F811
    looks: list[str] = []
    owners, versions = ask_review.placed_by, ask_review.read_asks
    monkeypatch.setattr(ask_review, "placed_by", lambda *a, **k: looks.append("owners") or owners(*a, **k))
    monkeypatch.setattr(ask_review, "read_asks", lambda *a, **k: looks.append("versions") or versions(*a, **k))
    key = _task_ask(db)["key"]
    sweep()
    assert "versions" not in looks
    looks.clear()
    sweep(minutes=1)  # its review is open, so nothing more is read
    assert looks == []
    _set_aside(db, rank, key)
    sweep.read_through(key, minutes=2)
    looks.clear()
    sweep(minutes=3)
    assert looks == ["owners", "versions"]  # Today emptied
    looks.clear()
    sweep(minutes=4)
    assert looks == ["owners"]  # it was empty already
