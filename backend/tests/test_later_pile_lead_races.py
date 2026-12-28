"""A lead's ``place`` when the ask moves under it: what lands between its checks and its write stands.

Each change is made by the code that makes it in use, inside the gap the tool leaves between reading
the ask and taking its write transaction, and the answer the lead reads must match what is stored.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from plans import ask_place, service
from plans.boundary import mutate
from tests.test_agent_later_asks import PERSON, _node_op, _task_ask
from tests.test_ask_pile_journeys import _ask, _document
from tests.test_conductor_api_words import scene  # noqa: F401
from tests.test_instruction_owners import workspace  # noqa: F401
from tests.test_later_pile_instances import _two_threads
from tests.test_later_pile_lead import WHY, _day, _draft, _due, _id, _shown, _views, rank  # noqa: F401
from tests.test_later_pile_places import _DbProxy, db, person  # noqa: F401


@pytest.fixture
def meanwhile(db, monkeypatch):  # noqa: F811
    """Run a change after ``place`` has read the ask and before it opens its write."""
    from tools import attention_place

    write = attention_place.write_transaction

    def arrange(change) -> None:
        def after(*args, **kwargs):
            monkeypatch.setattr(attention_place, "write_transaction", write)
            change()
            db.commit()
            return write(*args, **kwargs)
        monkeypatch.setattr(attention_place, "write_transaction", after)
    return arrange


@pytest.mark.parametrize("side", ["the person's Later", "the asker's date"])
def test_a_side_set_as_the_oldest_reply_is_read_survives(db, rank, meanwhile, monkeypatch, side):  # noqa: F811
    """Reading the oldest reply moves the row to the next one; the newest, so the version, is the same."""
    from doceditor import comment_thread_views

    monkeypatch.setattr(comment_thread_views, "get_db", lambda: _DbProxy(db))
    artifact, [(root, oldest), (_, newest)] = _two_threads(db, "user")
    db.execute("UPDATE threads SET project_id='project' WHERE id='doc-owner'")
    db.commit()
    key = f"doc:{artifact}"
    shown = f"{key}@{ask_place.probe(db, 'user', key).version}"

    def change():
        if side == "the person's Later":
            ask_place.person_move(db, "user", key, "later")
        else:
            _due(db, key, _day(12))
        db.commit()
        comment_thread_views.mark_viewed("user", artifact, root["id"], oldest["id"])

    meanwhile(change)
    answer = rank("place", key=shown, place="later", reason=WHY)
    row = db.execute("SELECT * FROM ask_places WHERE ask_key=?", (key,)).fetchone()
    assert row["ask_instance"] == newest["id"]
    if side == "the person's Later":
        assert "the person put this in Later themselves" in answer
        assert (row["person_place"], row["lead_place"]) == ("later", None)
    else:
        assert (row["asker_due"], row["lead_place"]) == (_day(12), "later")


def test_an_ask_answered_meanwhile_is_refused_and_leaves_no_row(db, rank, meanwhile):  # noqa: F811
    ask = _task_ask(db)
    shown = _shown(rank, ask["key"])
    meanwhile(ask["answer"])
    assert rank("place", key=shown, place="later", reason=WHY) == (
        f"Error: {ask['key']} is no longer waiting on the person, so there's nothing to place.")
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0


@pytest.mark.parametrize("to", ["later", "today"])
@pytest.mark.parametrize("change,line", [
    ("replaced", "Error: Other places asks in this scope, not you."),
    ("paused", "Error: Plan is paused."),
])
def test_a_lead_who_stops_leading_meanwhile_places_nothing(db, rank, meanwhile, to, change, line):  # noqa: F811
    """A pull-up counts whoever leads later, so one written after the lead changed would stay."""
    key = _task_ask(db)["key"]
    _due(db, key, _day(12))
    shown = _shown(rank, key)

    def stop():
        if change == "replaced":
            db.execute("UPDATE projects SET conductor_thread_id='other' WHERE id='project'")
        else:
            plan = service.ensure_plan("thread", "lead", db=db)
            mutate(plan.id, "pause", {"expected_revision": plan.revision}, actor=PERSON, provenance="test.lead",
                   mutation_id=_id(), db=db)

    meanwhile(stop)
    assert rank("place", key=shown, place=to, reason=WHY) == line
    assert db.execute("SELECT lead_place FROM ask_places").fetchone()["lead_place"] is None


def test_an_ask_made_local_only_meanwhile_is_not_placed(scene, monkeypatch):  # noqa: F811
    """The lead could read it when it was checked, and not when it is written."""
    from infra import config
    from registry.priorities_ownership import agent_priorities_files
    from tests.test_conductor_api_words import USER
    from tools import attention_place, attention_review

    db = scene["db"]
    db.execute("UPDATE projects SET conductor_thread_id=NULL")  # so the workspace agent places every ask
    db.commit()
    file = agent_priorities_files("agent", workspace=Path(config.WORKSPACE), db=db)[0]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("1. Ship the release\n")
    [errand] = [one for one in attention_review.read_list(db, "agent", USER, None).asks if "SEALED errand" in one.head]
    key, write = errand.order[-1], attention_place.write_transaction
    stored = [tuple(row) for row in db.execute("SELECT * FROM ask_places")]

    def seal_first(*args, **kwargs):
        db.execute("UPDATE threads SET local_only=1 WHERE id='sealed'")
        db.commit()
        return write(*args, **kwargs)
    monkeypatch.setattr(attention_place, "write_transaction", seal_first)
    answer = attention_place.place(db, "agent", USER, key=f"{key}@{errand.version}", to="later", until=None, reason=WHY)
    assert answer.startswith("Error: Unknown key ") and "SEALED" not in answer
    assert [tuple(row) for row in db.execute("SELECT * FROM ask_places")] == stored


def test_an_ask_rewritten_meanwhile_is_read_again_first(db, rank, meanwhile):  # noqa: F811
    ask = _task_ask(db)
    shown = _shown(rank, ask["key"])
    meanwhile(lambda: _node_op(db, ask["plan"], ask["node"], "edit", title="Sign both forms"))
    answer = rank("place", key=shown, place="later", reason=WHY)
    now = _shown(rank, ask["key"])
    assert now != shown and answer.startswith(
        f"Error: {ask['key']} changed since you read it. Read its page again, then place it. Its page now shows:\n"
        f"1. key {now}, task, \"Sign both forms\", age ")
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0


def test_only_new_words_bring_a_set_aside_task_back(db, rank):  # noqa: F811
    _task_ask(db)
    ask = _task_ask(db)
    rank("place", key=_shown(rank, ask["key"]), place="later", reason=WHY)
    before = service._node_row(db, ask["node"])["revision"]
    mutate(ask["plan"], "reorder", {"node_id": ask["node"], "expected_revision": before, "order_key": 0},
           actor=PERSON, provenance="test.lead", mutation_id=_id(), db=db)
    db.commit()
    assert service._node_row(db, ask["node"])["revision"] > before
    assert [place for place, _ in _views(rank, ask["key"])] == ["later", "later"]
    _node_op(db, ask["plan"], ask["node"], "edit", acceptance_criteria="Both forms are signed")
    assert _views(rank, ask["key"]) == [("today", None)] * 2


def test_a_new_comment_brings_a_set_aside_comment_task_back_and_reading_one_does_not(  # noqa: F811
        db, rank, monkeypatch):
    """One task stands for every comment on the document, so its words stay the same when one arrives."""
    from doc_feedback_helpers import seed_document
    from doceditor import comment_thread_views, comments, feedback_batches
    from infra.database import write_transaction
    from plans import person_comment_task
    from tools import attention_review

    monkeypatch.setattr(comment_thread_views, "get_db", lambda: _DbProxy(db))
    artifact = seed_document(db, "owner")

    def comment(body: str = "Please check this") -> tuple[dict, str]:
        with write_transaction(db, scope="test_comment") as tx:
            row, created = comments.create_with_status(
                artifact, body=body, author="Owner", author_kind="agent", author_thread_id="owner",
                tagged_user_id="user", db=tx)
            feedback_batches.record_comment(tx, row, created=created, delivery_policy=feedback_batches.IMMEDIATE)
            return row, person_comment_task.reconcile(tx, artifact)

    (first, node), _ = comment(), comment("And this")
    key = f"task:{node}"
    [block] = attention_review.read_list(db, "lead", "user", "project", only={key}).asks
    assert block.body.endswith("And this / Please check this")
    rank("place", key=_shown(rank, key), place="later", reason=WHY)
    comment_thread_views.mark_viewed("user", artifact, first["id"], first["id"])
    assert [place for place, _ in _views(rank, key)] == ["later", "later"]
    assert comment()[1] == node
    assert _views(rank, key) == [("today", None)] * 2


def test_a_draft_its_agent_set_aside_is_answered_where_the_list_shows_it(db, rank):  # noqa: F811
    from infra import config

    key = _draft(db)
    plan = service.ensure_plan("thread", "owner", db=db).id
    node = service.add_node(plan, kind="task", title="Send note", acceptance_criteria="Sent", db=db).id
    _ask(db, plan, node, _document(db, str(config.WORKSPACE / "drafts" / "note.eml")))
    _due(db, key, _day(12))
    shown = _shown(rank, key)
    _node_op(db, plan, node, "edit", later=True, reason="Waits behind the release")
    assert rank("place", key=shown, place="today", reason="Blocks the release") == (
        f"Placed: {key} stays in Later: its agent set this work aside.")
    assert [(place, reason["by"]) for place, reason in _views(rank, key)] == [("later", "agent")] * 2
