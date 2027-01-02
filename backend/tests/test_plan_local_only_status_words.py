"""A Local only chat's own words stay out of the plan lines an agent is given without asking.

Two lines name what the reader's own task waits on: the plan reminder beside a Turn's first tool
result, and the thin plan status in its digest and checkpoint. Each follows the notices' rule.
"""

from __future__ import annotations

import json

import pytest

from core.thread_family import delete_thread_family
from infra import local_only
from infra.database import write_transaction
from infra.passive_changes import materialize_pending_digest
from plans import service, status_context
from plans.current import read_checkpoint_status, read_current_status
from plans.upkeep_notice import notice_for
from tests.test_plan_conductor_task_adds import PLAIN_AGENT, WORKSPACE_CONDUCTOR, _mutate, db  # noqa: F401
from tests.test_plan_local_only_chat_notices import LOCAL, TITLE, _end, _mark, _model, _task, _wait_on

OWN = "Pay the baker"
#: The reader and whose rule applies: a chat's own mark, or its project's setting.
RULES = pytest.mark.parametrize("rule", ["chat", "project"])
ENDS = pytest.mark.parametrize("failed", [False, True], ids=["waiting", "failed"])


@pytest.fixture(autouse=True)
def _models(monkeypatch):
    """Every model but ``LOCAL`` runs in the cloud."""
    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, *, db: selector != LOCAL)


def _held(db, rule: str | None, *, failed: bool = False, model: str | None = None):
    """The reader, whose started task waits on one in the lane's plan, under this rule."""
    reader = WORKSPACE_CONDUCTOR if rule == "project" else PLAIN_AGENT
    foreign = _task(db, "lane", TITLE)
    own = _task(db, str(reader.thread_id), OWN)
    _mutate(db, own.plan_id, "start", {"node_id": own.id, "expected_revision": own.revision}, reader)
    _wait_on(db, reader, service.get_node(own.id, db=db), foreign)
    if model:
        _model(db, str(reader.thread_id), model)
    if failed:
        _end(db, foreign.plan_id, foreign.id, "failed")
    if rule == "chat":
        _mark(db)
    elif rule == "project":
        db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('project-a',1)")
        db.commit()
    return reader, own


def _status(db, own) -> str:
    computed = status_context.compute_status(db, service._plan_row(db, own.plan_id))
    assert computed is not None
    return computed[0]


@RULES
@ENDS
def test_the_reminder_leaves_out_the_words(db, rule, failed):
    reader, _own = _held(db, rule, failed=failed)

    line = notice_for(db, reader.thread_id, "bash")
    assert OWN in line and ".." not in line
    assert TITLE not in line and "lane" not in line


@RULES
@ENDS
def test_the_status_line_leaves_out_the_words(db, rule, failed):
    _reader, own = _held(db, rule, failed=failed)

    line = _status(db, own)
    assert OWN in line
    assert TITLE not in line and "lane" not in line


@RULES
def test_a_checkpoints_plan_status_leaves_out_the_words(db, rule):
    reader, _own = _held(db, rule)

    line = json.dumps(read_checkpoint_status(actor=reader, db=db))
    assert OWN in line
    assert TITLE not in line and "lane" not in line


def _digest(db, reader) -> str:
    accepted = materialize_pending_digest(db, reader.thread_id)
    db.commit()
    assert accepted is not None
    return db.execute("SELECT content FROM messages WHERE id=?", (accepted.message_id,)).fetchone()[0]


def _computes(monkeypatch) -> list[str]:
    real, plans = status_context.compute_status, []

    def counted(db, row, **kw):
        plans.append(str(row["id"]))
        return real(db, row, **kw)

    monkeypatch.setattr(status_context, "compute_status", counted)
    return plans


@RULES
def test_a_line_stored_before_the_rule_held_it_is_rebuilt_before_it_is_sent(db, rule):
    reader, own = _held(db, rule)
    stored = [str(row[0]) for row in db.execute(
        "SELECT summary FROM context_change_journal WHERE object_id=? AND change_kind='plan.status'", (own.plan_id,))]
    assert TITLE in stored[-1]  # written before the setting, as a line from an earlier build would be
    assert not db.execute("SELECT 1 FROM plan_status_dirty WHERE plan_id=?", (own.plan_id,)).fetchone()

    content = _digest(db, reader)
    assert OWN in content
    assert TITLE not in content and "lane" not in content


def test_only_an_undelivered_line_about_another_plans_task_is_rebuilt(db, monkeypatch):
    reader, own = _held(db, None)
    _digest(db, reader)
    computed = _computes(monkeypatch)

    materialize_pending_digest(db, reader.thread_id)
    db.commit()
    assert computed == []  # nothing is waiting to be sent

    edge = db.execute("SELECT depends_on_node_id FROM plan_node_dependencies WHERE node_id=?", (own.id,)).fetchone()[0]
    _mutate(db, own.plan_id, "remove_dependency", {
        "node_id": own.id, "depends_on_node_id": edge,
        "expected_revision": service.get_node(own.id, db=db).revision}, reader)
    computed.clear()
    _digest(db, reader)
    assert computed == []  # a new line, but it names no other plan's task


@pytest.mark.parametrize("model", ["cloud/model", LOCAL], ids=["cloud reader", "local reader"])
def test_a_wait_on_a_deleted_chats_task_says_so_without_its_title(db, model):
    reader, own = _held(db, None, failed=True, model=model)
    db.execute("PRAGMA foreign_keys=OFF")  # as on the app's own connections
    with write_transaction(db, scope="test_delete_chat") as connection:
        delete_thread_family(connection, ["lane"])

    for line in (notice_for(db, reader.thread_id, "bash"), _status(db, own)):
        assert OWN in line and "deleted chat" in line
        assert TITLE not in line


# --- as before ---


@pytest.mark.parametrize("rule,model", [(None, None), ("chat", LOCAL), ("project", LOCAL)],
                         ids=["nothing marked", "chat, local reader", "project, Local only reader"])
def test_a_reader_who_may_have_the_words_still_gets_them(db, rule, model):
    reader, own = _held(db, rule, model=model)
    if rule == "project":  # The project's rule asks whether the reader's own chat is Local only.
        db.execute("UPDATE threads SET local_only=1 WHERE id=?", (reader.thread_id,))
        db.commit()

    assert TITLE in notice_for(db, reader.thread_id, "bash")
    assert TITLE in _status(db, own)


def test_a_projects_words_stay_inside_it_whatever_model_the_reader_is_on(db):
    reader, own = _held(db, "project", model=LOCAL)

    assert TITLE not in notice_for(db, reader.thread_id, "bash")
    assert TITLE not in _status(db, own)


def test_a_plan_read_is_as_it_was(db):
    reader, own = _held(db, None)

    def read() -> str:
        node = read_current_status(actor=reader, node_id=own.id, db=db)
        assert node is not None
        return json.dumps(node["execution"], sort_keys=True)

    before = read()
    assert TITLE in before
    _mark(db)
    assert read() == before
