"""What ``attention_rank`` returns for the asks of a Local only project.

Each ask is raised by its real producer and read through the tool's own operations. The workspace
agent on a cloud model is fenced from a Local only project; the project's own lead is not.
"""

from __future__ import annotations

import json

import pytest

from infra.conductor import set_scope_coordinator
from infra.project_fence import WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY_CHAT
from llm.locality import set_project_cloud_models_off
from plans import service
from tests.test_agent_later_asks import _task_ask, ask  # noqa: F401
from tests.test_later_pile_places import _DbProxy, db, person  # noqa: F401
from tools.attention_place import split_version

WORDS = ("Sealed bid", "Owner", "Project")


@pytest.fixture
def rank(db, person, monkeypatch):  # noqa: F811
    """``attention_rank`` as the workspace agent (``agent``) or the project's lead (``lead``) calls it."""
    from tools import attention_rank

    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('open','Open','t','t')")
    for thread, title, project in (("lead", "Lead", "project"), ("agent", "Workspace agent", None),
                                   ("open-owner", "Open owner", "open")):
        db.execute("INSERT INTO threads (id,user_id,project_id,title,model,created_at,updated_at)"
                   " VALUES (?,'user',?,?,'test/model','t','t')", (thread, project, title))
    db.execute("UPDATE projects SET conductor_thread_id='lead' WHERE id='project'")
    set_scope_coordinator("workspace", "agent", db=db)
    db.commit()
    monkeypatch.setattr(attention_rank, "get_db", lambda: _DbProxy(db))

    def call(operation, thread="agent", items=None):
        project = "project" if thread == "lead" else None
        return attention_rank._run(thread, {"user_id": "user", "project_id": project}, operation, items)

    return call


def _local_only(db, project: str = "project", on: bool = True) -> None:  # noqa: F811
    set_project_cloud_models_off(project, cloud_models_off=on, db=db)
    db.commit()


def _items(rank, thread="agent") -> dict[str, dict]:
    """The read's items by key, its version apart, without the ages, which move with the clock."""
    items = json.loads(rank("read", thread))["items"]
    assert all(isinstance(item.pop("age_seconds"), int) for item in items)
    for item in items:
        item["key"], item["version"] = split_version(item["key"])
        assert bool(item["version"]) == (item["kind"] != "draft")  # which only the person or its own agent moves
    return {item["key"]: item for item in items}


def test_every_kind_of_ask_keeps_its_facts_and_withholds_its_words(db, rank, ask):  # noqa: F811
    from infra import config, held_replies
    from tools import action_drafts

    note = config.WORKSPACE / "drafts" / "note.eml"
    note.parent.mkdir(exist_ok=True)
    note.write_bytes(b"Subject: Sealed bid\n\nHello")
    held_replies.hold(user_id="user", sender_thread_id="owner", recipient_thread_id="lead",
                      text="Sealed bid", via="tool", db=db)
    action_drafts.create_draft("owner", "email", "drafts/note.eml", b"Subject: Sealed bid\n\nHello", db=db)
    db.commit()
    keys = list(_items(rank))
    assert len(keys) == 3 and ask["key"] in keys
    assert rank("set", items=[{"key": key, "reason": "Sealed bid first"} for key in keys]).startswith("Ranked 3")
    before = _items(rank)

    _local_only(db)
    after = _items(rank)
    assert list(after) == list(before)
    for key, item in after.items():
        was = before[key]
        assert (item["key"], item["version"], item["kind"]) == (was["key"], was["version"], was["kind"])
        assert item["title"] == WITHHELD_LOCAL_ONLY
        assert item["source"] == {
            **was["source"], "thread_label": WITHHELD_LOCAL_ONLY, "project_label": WITHHELD_LOCAL_ONLY}
        assert item["rank"] == {**was["rank"], "reason": WITHHELD_LOCAL_ONLY}


def test_a_project_that_is_not_local_only_reads_the_same_beside_one_that_is(db, rank):  # noqa: F811
    hidden = _task_ask(db)["key"]
    plan = service.ensure_plan("thread", "open-owner", db=db)
    node = service.add_node(plan.id, kind="task", title="Open ask", acceptance_criteria="Done",
                            assignee="user", db=db)
    db.commit()
    shown = f"task:{node.id}"
    before = _items(rank)
    assert before[shown]["source"]["project_id"] == "open"
    _local_only(db)
    after = _items(rank)
    assert after[shown] == before[shown]
    assert after[hidden]["title"] == WITHHELD_LOCAL_ONLY


def test_readers_inside_the_fence_read_what_they_did(db, rank, ask):  # noqa: F811
    lead, agent = _items(rank, "lead"), _items(rank)
    _local_only(db)
    assert _items(rank, "lead") == lead
    assert _items(rank) != agent
    db.execute("UPDATE threads SET local_only=1 WHERE id='agent'")
    db.commit()
    assert _items(rank) == agent


def _mark(db, thread: str) -> None:  # noqa: F811
    db.execute("UPDATE threads SET local_only=1 WHERE id=?", (thread,))
    db.commit()


@pytest.mark.parametrize("project", ["project", None])
def test_a_chat_marked_local_only_withholds_its_asks_where_its_project_does_not(db, rank, project):  # noqa: F811
    hidden = _task_ask(db)["key"]
    db.execute("UPDATE threads SET project_id=? WHERE id='owner'", (project,))
    db.commit()
    assert rank("set", items=[{"key": hidden, "reason": "Sealed bid first"}]).startswith("Ranked 1")
    before = _items(rank)[hidden]
    assert before["source"]["project_id"] == project

    _mark(db, "owner")
    after = _items(rank)[hidden]
    assert after["title"] == after["rank"]["reason"] == after["source"]["thread_label"] == WITHHELD_LOCAL_ONLY_CHAT
    assert after["source"]["thread_id"] == before["source"]["thread_id"]
    assert not [word for word in WORDS if word in json.dumps(after)]


def test_a_marked_chat_is_read_on_a_local_model_and_leaves_other_chats_alone(db, rank, monkeypatch):  # noqa: F811
    from infra import local_only

    hidden = _task_ask(db)["key"]
    plan = service.ensure_plan("thread", "open-owner", db=db)
    node = service.add_node(plan.id, kind="task", title="Open ask", acceptance_criteria="Done",
                            assignee="user", db=db)
    db.commit()
    before = _items(rank)
    _mark(db, "owner")
    after = _items(rank)
    assert after[hidden] != before[hidden]
    assert after[f"task:{node.id}"] == before[f"task:{node.id}"]
    # The project's lead on a cloud model is a cloud reader of a marked chat too.
    assert _items(rank, "lead")[hidden]["title"] == WITHHELD_LOCAL_ONLY_CHAT
    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, *, db: False)
    assert _items(rank) == before


@pytest.mark.parametrize("status", ["preparing", "failed"])
@pytest.mark.parametrize(("model", "pending", "withheld"), [
    ("cloud", "local", True), ("local", "cloud", True), ("cloud", "cloud", True), ("local", "local", False)])
def test_a_reader_switching_models_is_judged_by_both(
    db, rank, monkeypatch, status, model, pending, withheld,  # noqa: F811
):
    from infra import local_only

    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, *, db: selector.startswith("cloud"))
    hidden = _task_ask(db)["key"]
    before = _items(rank)[hidden]
    _mark(db, "owner")
    db.execute("UPDATE threads SET model=?, pending_model=?, switch_status=? WHERE id='agent'",
               (f"{model}/now", f"{pending}/next", status))
    db.commit()
    after = _items(rank)[hidden]
    assert (after["title"] == WITHHELD_LOCAL_ONLY_CHAT) is withheld
    assert (after == before) is not withheld


def test_a_held_message_follows_the_chat_that_wrote_it(db, rank):  # noqa: F811
    from infra import held_replies

    db.execute("INSERT INTO threads (id,user_id,project_id,title,model,spawned_by,local_only,created_at,updated_at)"
               " VALUES ('worker','user','project','Worker','test/model','owner',1,'t','t')")
    held_replies.hold(user_id="user", sender_thread_id="worker", recipient_thread_id="lead",
                      text="Sealed bid", via="tool", db=db)
    db.commit()
    [item] = _items(rank).values()
    assert item["source"]["thread_id"] == "owner"  # the row names the visible chat, which isn't marked
    assert item["title"] == WITHHELD_LOCAL_ONLY_CHAT


def test_a_fenced_ranker_can_still_order_the_ask(db, rank, ask):  # noqa: F811
    _local_only(db)
    [key] = _items(rank)
    assert rank("set", items=[{"key": key, "reason": "Oldest first"}]) == (
        "Ranked 1 for workspace; the person sees this order now.")
    assert db.execute("SELECT item_key, reason FROM activity_ranks").fetchone()[:] == (key, "Oldest first")


def test_refusals_and_the_note_about_new_asks_carry_no_words(db, rank, monkeypatch):  # noqa: F811
    from automation.continuation.sources import activity_ranking
    from infra.activity_ranking import REASON_MAX_CHARS

    key = _task_ask(db)["key"]
    db.execute("UPDATE plan_nodes SET title='Sealed bid'")
    db.commit()
    assert _items(rank)[key]["title"] == "Sealed bid"
    _local_only(db)
    good = {"key": key, "reason": "First"}
    refused = [rank("set", items=items) for items in (
        None, ["x"], [{"key": "task:gone", "reason": "First"}], [good, good], [{"key": key, "reason": " "}],
        [{"key": key, "reason": "x" * (REASON_MAX_CHARS + 1)}], [{"key": key, "reason": "a\nb"}])]
    assert all(line.startswith("Error:") for line in refused)

    activity_ranking.ActivityRankingSource().prepare("2026-01-01T00:00:00+00:00", db=db)
    notes = [row["summary"] for row in db.execute(
        "SELECT summary FROM context_change_journal WHERE object_kind='thread_context' AND object_id='agent' "
        "AND json_extract(details_json,'$.kind')='activity_rank'")]
    assert len(notes) == 1 and key in notes[0]
    for line in [*refused, *notes]:
        assert not [word for word in WORDS if word in line], line
