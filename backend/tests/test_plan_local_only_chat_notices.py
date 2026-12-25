"""A Local only chat's own words stay out of the plan notices sent to an agent on a cloud model.

The chat is marked by itself, not through its project. The notice still arrives and names the
task and how it ended by id, and it carries the words again once its reader is on a local model.
"""

from __future__ import annotations

import json

import pytest

from core.thread_family import delete_thread_family
from infra import local_only
from infra.database import write_transaction
from infra.project_fence import WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY_CHAT
from plans import close_next, service, withheld_projection
from plans.close_next_bounds import WAIT_MAX_BYTES
from plans.current import read_current_plan, read_current_status
from tests.test_plan_conductor_task_adds import (  # noqa: F401
    PLAIN_AGENT, PROJECT_CONDUCTOR, WORKSPACE_CONDUCTOR, _add, _mutate, db,
)

TITLE, REASON = "Count the till", "Forty short on Friday"
ADDED = "Refresh lane context"
LOCAL = "local/model"
CONDUCTORS = pytest.mark.parametrize(
    "actor", [PROJECT_CONDUCTOR, WORKSPACE_CONDUCTOR], ids=["conductor", "corsia-agent"])
ENDINGS = pytest.mark.parametrize("how", ["done", "closed"])
SENT = pytest.mark.parametrize("why", ["reader on a local model", "chat not marked"])


@pytest.fixture(autouse=True)
def _models(monkeypatch):
    """Every model but ``LOCAL`` runs in the cloud."""
    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, *, db: selector != LOCAL)


def _mark(db) -> None:
    db.execute("UPDATE threads SET local_only=1 WHERE id='lane'")
    db.commit()


def _model(db, thread_id: str, model: str) -> None:
    db.execute("UPDATE threads SET model=? WHERE id=?", (model, thread_id))
    db.commit()


def _task(db, owner: str, title: str):
    plan = service.ensure_plan("thread", owner, db=db)
    node = service.add_node(plan.id, kind="task", title=title, acceptance_criteria="Checked", db=db)
    db.commit()
    return node


def _wait_on(db, actor, node, prerequisite) -> None:
    _mutate(db, node.plan_id, "add_dependency", {
        "node_id": node.id, "depends_on_node_id": prerequisite.id, "expected_revision": node.revision}, actor)


def _end(db, plan_id: str, node_id: str, how: str) -> None:
    def write(operation: str, **params) -> None:
        row = db.execute("SELECT revision FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
        _mutate(db, plan_id, operation, {"node_id": node_id, "expected_revision": row["revision"], **params})

    if how == "closed":
        write("close_node", reason=REASON)
        return
    if db.execute("SELECT state FROM plan_nodes WHERE id=?", (node_id,)).fetchone()["state"] != "active":
        write("start")
    if how == "failed":
        write("fail")
        return
    write("mark_done", evidence=REASON, verification_result="passed")


def _added(db, actor, how: str, *, mark: bool = True) -> str:
    """The task ``actor`` added to the lane's plan, ended by the lane; its id."""
    plan = service.ensure_plan("thread", "lane", db=db)
    db.commit()
    node = _add(db, plan.id, actor)
    if mark:
        _mark(db)
    _end(db, plan.id, node["id"], how)
    return node["id"]


def _notice(db, thread_id: str, kind: str) -> tuple[str, dict]:
    """The one notice of this kind the thread was sent: its line and its facts."""
    rows = db.execute(
        "SELECT content FROM messages WHERE thread_id=? AND id LIKE ?", (thread_id, f"plan-wake:{kind}:%")).fetchall()
    assert len(rows) == 1
    line, facts = rows[0]["content"].split("\n")
    return line, json.loads(facts)


def _stored(db, thread_id: str) -> str:
    """Everything kept in the plan notices the thread was sent, in every column."""
    rows = db.execute("SELECT * FROM messages WHERE thread_id=? AND id LIKE 'plan-wake:%'", (thread_id,)).fetchall()
    assert rows
    return json.dumps([dict(row) for row in rows], default=str)


# --- withheld ---


@CONDUCTORS
@pytest.mark.parametrize("how", ["done", "failed", "closed"])
def test_who_added_the_task_hears_which_ended_and_how_without_its_words(db, actor, how):
    node_id = _added(db, actor, how)

    line, facts = _notice(db, actor.thread_id, "conductor_task_settled")
    ended = {"done": "is done", "failed": "failed", "closed": "was closed"}[how]
    assert line == (
        f"[CORSIA plan] The task you added in a Local only chat's plan {ended}. Its words are withheld."
        " Check that the outcome is what you needed; add a new task if it is not.")
    assert facts["task"] == {"node_id": node_id, "outcome": how}
    stored = _stored(db, actor.thread_id)
    assert ADDED not in stored and REASON not in stored


@pytest.mark.parametrize("actor", [PLAIN_AGENT, WORKSPACE_CONDUCTOR], ids=["agent", "corsia-agent"])
@pytest.mark.parametrize("how,meaning", [
    ("done", "is done; Pay the baker can go."),
    ("failed", "failed; Pay the baker cannot go until you remove that dependency or close it."),
    ("closed", "was closed before it was done; Pay the baker no longer waits on it."
               " Check whether it still needs that work."),
])
def test_who_waited_on_the_task_hears_what_it_means_for_their_own_without_its_title(db, actor, how, meaning):
    task, held = _task(db, "lane", TITLE), _task(db, actor.thread_id, "Pay the baker")
    _wait_on(db, actor, held, task)
    _mark(db)
    _end(db, task.plan_id, task.id, how)

    line, facts = _notice(db, actor.thread_id, "prerequisite_settled")
    assert line == f"[CORSIA plan] A task in a Local only chat's plan {meaning}"
    assert facts["prerequisite"] == {"node_id": task.id, "outcome": how}
    if how == "failed":  # its own task is still stuck, and the list says on what
        assert {row["id"]: row["wait"] for row in facts["next"]["open_tasks"]}[held.id] == (
            "blocked: A task in a Local only chat's plan failed")
    stored = _stored(db, actor.thread_id)
    assert TITLE not in stored and "lane's plan" not in stored


def test_what_comes_next_in_a_notice_names_a_wait_on_the_chat_without_its_title(db):
    """The conductor's own task still waits on one of the lane's when the one it added ends."""
    held = _task(db, "project-conductor", "Pay the baker")
    _wait_on(db, PROJECT_CONDUCTOR, held, _task(db, "lane", TITLE))
    _added(db, PROJECT_CONDUCTOR, "closed")

    _line, facts = _notice(db, "project-conductor", "conductor_task_settled")
    assert {row["id"]: row["wait"] for row in facts["next"]["open_tasks"]}[held.id] == (
        "blocked: Waiting for a task in a Local only chat's plan")
    assert TITLE not in _stored(db, "project-conductor")


def test_a_block_with_several_waits_asks_the_readers_model_once(db, monkeypatch):
    for title in ("Pay the baker", "Order flour", "Mend the oven"):
        _wait_on(db, PROJECT_CONDUCTOR, _task(db, "project-conductor", title), _task(db, "lane", f"{TITLE} {title}"))
    asked = []
    rule = withheld_projection.send_needs_hold
    monkeypatch.setattr(withheld_projection, "send_needs_hold", lambda *a, **k: asked.append(a) or rule(*a, **k))
    plan_id = service.ensure_plan("thread", "project-conductor", db=db).id
    _mark(db)

    block = withheld_projection.wake_next(
        close_next.executor_next(db, plan_id, "project-conductor"),
        recipient="project-conductor", plan_id=plan_id, db=db, sent=True)
    waits = [row["wait"] for row in block["open_tasks"]]
    assert waits == ["blocked: Waiting for a task in a Local only chat's plan"] * 3
    assert len(asked) == 1


@pytest.mark.parametrize("model,pending", [(None, None), (LOCAL, "cloud/model")], ids=["none yet", "moving to cloud"])
def test_the_model_the_notice_will_run_on_decides(db, model, pending):
    db.execute("UPDATE threads SET model=?, pending_model=?, switch_status=? WHERE id='plain-agent'",
               (model, pending, pending and "preparing"))
    _mark(db)

    assert withheld_projection.notice_words(db, recipient="plain-agent", owners=["lane"]) == {
        "lane": WITHHELD_LOCAL_ONLY_CHAT}


def test_a_rule_that_cannot_be_read_withholds_them_and_the_notice_still_arrives(db, monkeypatch, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("no catalog")

    monkeypatch.setattr(local_only, "_is_cloud", boom)
    node_id = _added(db, PROJECT_CONDUCTOR, "closed")

    line, facts = _notice(db, "project-conductor", "conductor_task_settled")
    assert "Its words are withheld." in line and facts["task"]["node_id"] == node_id
    logged = [record.getMessage() for record in caplog.records if record.name == "plans.withheld_projection"]
    assert logged and all("from lane to project-conductor" in message for message in logged)
    assert not any(word in message for message in logged for word in (ADDED, REASON))


@pytest.mark.parametrize("model", ["cloud/model", LOCAL], ids=["cloud reader", "local reader"])
@pytest.mark.parametrize("marked", [False, True], ids=["never marked", "marked"])
def test_a_wait_on_a_deleted_chats_failed_task_names_neither_the_task_nor_a_rule(db, caplog, marked, model):
    """No rule can be asked about a deleted chat, so every reader gets the same words; other chats keep their rule."""
    db.execute("INSERT INTO threads (id,user_id,project_id,title,model,created_at,updated_at,local_only)"
               " VALUES ('marked-lane','user','project-a','marked-lane',?,'t','t',1)", (LOCAL,))
    _model(db, "plain-agent", model)
    if marked:
        _mark(db)
    failed, beside = _task(db, "lane", TITLE), _task(db, "marked-lane", "Weigh the flour")
    held, other = _task(db, "plain-agent", "Pay the baker"), _task(db, "plain-agent", "Order flour")
    _wait_on(db, PLAIN_AGENT, held, failed)
    _wait_on(db, PLAIN_AGENT, other, beside)
    _end(db, failed.plan_id, failed.id, "failed")
    db.execute("DELETE FROM messages WHERE thread_id='plain-agent'")
    db.commit()
    db.execute("PRAGMA foreign_keys=OFF")  # as on the app's own connections
    with write_transaction(db, scope="test_delete_chat") as connection:
        delete_thread_family(connection, ["lane"])

    _wait_on(db, PLAIN_AGENT, _task(db, "plain-agent", "Sweep up"), last := _task(db, "project-conductor", "Open up"))
    _mutate(db, last.plan_id, "close_node", {
        "node_id": last.id, "expected_revision": last.revision, "reason": "Not needed"}, PROJECT_CONDUCTOR)

    waits = {row["id"]: row["wait"] for row in _notice(db, "plain-agent", "prerequisite_settled")[1]["next"]["open_tasks"]}
    assert waits[held.id] == "blocked: A task in a deleted chat's plan failed"
    assert waits[other.id] == ("blocked: Waiting for Weigh the flour (marked-lane's plan)" if model == LOCAL
                               else "blocked: Waiting for a task in a Local only chat's plan")
    assert TITLE not in _stored(db, "plain-agent")
    assert not [record for record in caplog.records if record.name == "plans.withheld_projection"]


@pytest.mark.parametrize("model", ["cloud/model", LOCAL], ids=["cloud reader", "local reader"])
@pytest.mark.parametrize("how", ["done", "failed"])
def test_a_wait_on_a_deleted_chats_phase_does_not_say_it_failed(db, how, model):
    """Deleting a chat leaves open a phase whose steps had all ended, so the wait on it stays."""
    _model(db, "plain-agent", model)
    plan = service.ensure_plan("thread", "lane", db=db)
    phase = service.add_node(plan.id, kind="phase", title="Close the shop", acceptance_criteria="Checked", db=db)
    step = service.add_node(plan.id, kind="task", title=TITLE, acceptance_criteria="Checked", parent_id=phase.id, db=db)
    db.commit()
    held = _task(db, "plain-agent", "Pay the baker")
    _wait_on(db, PLAIN_AGENT, held, phase)
    _end(db, plan.id, step.id, how)
    db.execute("DELETE FROM messages WHERE thread_id='plain-agent'")
    db.commit()
    db.execute("PRAGMA foreign_keys=OFF")  # as on the app's own connections
    with write_transaction(db, scope="test_delete_chat") as connection:
        delete_thread_family(connection, ["lane"])

    _wait_on(db, PLAIN_AGENT, _task(db, "plain-agent", "Sweep up"), last := _task(db, "project-conductor", "Open up"))
    _mutate(db, last.plan_id, "close_node", {
        "node_id": last.id, "expected_revision": last.revision, "reason": "Not needed"}, PROJECT_CONDUCTOR)

    waits = {row["id"]: row["wait"] for row in _notice(db, "plain-agent", "prerequisite_settled")[1]["next"]["open_tasks"]}
    assert waits[held.id] == "blocked: Waits on work in a deleted chat's plan; nobody will finish it"
    assert len(waits[held.id].encode()) <= WAIT_MAX_BYTES
    assert "Close the shop" not in _stored(db, "plain-agent")


def test_an_archived_chat_keeps_the_ordinary_rule(db):
    db.execute("UPDATE threads SET lifecycle_state='archived' WHERE id='lane'")
    assert withheld_projection.notice_words(db, recipient="plain-agent", owners=["lane"]) == {}
    _mark(db)
    assert withheld_projection.notice_words(db, recipient="plain-agent", owners=["lane"]) == {
        "lane": WITHHELD_LOCAL_ONLY_CHAT}


# --- as before ---


@CONDUCTORS
@ENDINGS
@SENT
def test_who_added_the_task_is_sent_its_words(db, actor, how, why):
    if why == "reader on a local model":
        _model(db, actor.thread_id, LOCAL)
    _added(db, actor, how, mark=why != "chat not marked")

    line, facts = _notice(db, actor.thread_id, "conductor_task_settled")
    ended = {"done": "is done", "closed": "was closed"}[how]
    assert line == (
        f"[CORSIA plan] The task you added, {ADDED}, in lane's plan {ended}: {REASON}."
        " Check that the outcome is what you needed; add a new task if it is not.")
    assert set(facts) == {"next"}


@ENDINGS
@SENT
def test_who_waited_on_the_task_is_sent_its_title(db, how, why):
    if why == "reader on a local model":
        _model(db, "plain-agent", LOCAL)
    task = _task(db, "lane", TITLE)
    _wait_on(db, PLAIN_AGENT, _task(db, "plain-agent", "Pay the baker"), task)
    if why != "chat not marked":
        _mark(db)
    _end(db, task.plan_id, task.id, how)

    assert _notice(db, "plain-agent", "prerequisite_settled")[0].startswith(f"[CORSIA plan] {TITLE} in lane's plan ")


@pytest.mark.parametrize("marked", [False, True], ids=["project alone", "project and chat"])
def test_a_local_only_projects_notice_is_as_it_was(db, marked):
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('project-a',1)")
    _added(db, WORKSPACE_CONDUCTOR, "closed", mark=marked)

    line, facts = _notice(db, "workspace-conductor", "conductor_task_settled")
    assert line == WITHHELD_LOCAL_ONLY
    assert set(facts) == {"next"}


def test_plan_reads_are_as_they_were(db, monkeypatch):
    """Marking the chat changes no plan read, nor a plan edit's own reply: only what is sent asks this rule."""
    monkeypatch.setattr(service, "_now", lambda: "2026-01-01T00:00:00+00:00")
    task, held = _task(db, "lane", TITLE), _task(db, "plain-agent", "Pay the baker")
    _wait_on(db, PLAIN_AGENT, held, task)

    def reads() -> str:
        found = [read_current_plan(actor=PLAIN_AGENT, db=db), read_current_plan(actor=PLAIN_AGENT, thread_id="lane", db=db)]
        found += [read_current_status(actor=PLAIN_AGENT, thread_id=owner, node_id=node_id, db=db)
                  for owner, node_id in ((None, None), ("lane", None), (None, held.id), ("lane", task.id))]
        found.append(withheld_projection.wake_next(
            close_next.executor_next(db, held.plan_id, "plain-agent"),
            recipient="plain-agent", plan_id=held.plan_id, db=db))
        assert TITLE in json.dumps(found[-1])
        return json.dumps(found, sort_keys=True, default=str)

    before = reads()
    assert TITLE in before
    _mark(db)
    assert reads() == before
